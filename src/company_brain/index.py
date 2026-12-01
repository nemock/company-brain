"""Derived search and graph index for a vault.

The markdown files stay the source of truth. This module builds a
disposable SQLite file from them, ``<vault>/_system/cb-index.sqlite``, with:

* a ``nodes`` table (retrieval-relevant frontmatter, body, raw frontmatter JSON),
* an ``edges`` table (one row per declared edge, indexed both directions),
* an FTS5 full-text table over title, summary, tags, applicable_when and body,
  ranked with BM25.

The index is never edited by hand and never committed (the vault
``.gitignore`` ignores it). Every read checks a fingerprint of the node
files (relative path, mtime, size); if anything changed, the index is
rebuilt before answering. That keeps it disposable: delete it any time.

A rebuild is a full rebuild into a temp file followed by an atomic rename,
so a concurrent reader never sees a half-built index. If ``_system/`` is
not writable, the index is built in memory for the one call.

Not to be confused with ``_system/INDEX.md`` (the human/agent-readable
node catalog that ``cb maintain rebuild-index`` writes).

Public API:

* :func:`open_index` — return a fresh, up-to-date connection.
* :func:`build_index` — force a rebuild and report stats.
* :func:`search` — ranked full-text search with optional filters.
* :func:`neighbors` — multi-hop edge walk from one node.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .temporal import coerce_date
from .vault import VaultNotFoundError, iter_node_files, load_vault

INDEX_FILENAME = "cb-index.sqlite"

# Bump when the table layout changes; a mismatch forces a rebuild.
INDEX_SCHEMA_VERSION = "2"

# BM25 column weights, in FTS column order: title, summary, tags,
# applicable_when, body. A hit in the title or one-line summary says far
# more about relevance than a hit somewhere in a long body.
_BM25_WEIGHTS = (10.0, 5.0, 3.0, 3.0, 1.0)

MAX_NEIGHBOR_DEPTH = 3

# Words that carry no retrieval signal in a natural-language question.
# Kept short on purpose: BM25's IDF already discounts common terms; this
# list only removes words that would otherwise match nearly every node.
_STOPWORDS = frozenset(
    """a an and are as at be by do does for from how in is it of on or our
    should that the this to was we what when where which who why will with
    you your""".split()
)

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


class SearchIndexError(Exception):
    """Base class for search-index errors."""


class FTSUnavailableError(SearchIndexError):
    """This Python's SQLite build lacks the FTS5 extension."""


class EmptyQueryError(SearchIndexError):
    """The query had no searchable terms (empty, or only stopwords)."""


class UnknownNodeError(SearchIndexError):
    """The requested node id is not in the vault."""


@dataclass
class IndexStats:
    path: str
    in_memory: bool
    rebuilt: bool
    built_at: str
    node_count: int
    edge_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "in_memory": self.in_memory,
            "rebuilt": self.rebuilt,
            "built_at": self.built_at,
            "node_count": self.node_count,
            "edge_count": self.edge_count,
        }


# ---------------------------------------------------------------------------
# Opening and building
# ---------------------------------------------------------------------------


def index_path(vault_path: Path) -> Path:
    return vault_path / "_system" / INDEX_FILENAME


def open_index(
    vault_path: Path, *, rebuild: bool = False
) -> tuple[sqlite3.Connection, IndexStats]:
    """Return a connection to an up-to-date index, rebuilding if needed.

    Raises :class:`VaultNotFoundError` for a missing or non-vault path and
    :class:`FTSUnavailableError` when SQLite has no FTS5.
    """

    _require_fts5()
    # load_vault raises VaultNotFoundError for us; we need the nodes anyway
    # if a rebuild turns out to be necessary, but avoid parsing when the
    # fingerprint still matches.
    _check_is_vault(vault_path)
    fingerprint = _fingerprint(vault_path)
    db_path = index_path(vault_path)

    if not rebuild and db_path.is_file():
        conn = _try_open_existing(db_path, fingerprint)
        if conn is not None:
            return conn, _stats(conn, db_path, in_memory=False, rebuilt=False)

    try:
        _rebuild_to_file(vault_path, db_path, fingerprint)
    except (OSError, sqlite3.Error):
        # Read-only vault (or a locked/unwritable _system/): serve this one
        # call from memory rather than failing.
        conn = sqlite3.connect(":memory:")
        _populate(conn, vault_path, fingerprint)
        return conn, _stats(conn, db_path, in_memory=True, rebuilt=True)

    conn = sqlite3.connect(db_path)
    return conn, _stats(conn, db_path, in_memory=False, rebuilt=True)


def build_index(vault_path: Path, *, force: bool = True) -> IndexStats:
    """Build (or refresh) the index and return its stats."""

    conn, stats = open_index(vault_path, rebuild=force)
    conn.close()
    return stats


def _require_fts5() -> None:
    try:
        probe = sqlite3.connect(":memory:")
        probe.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        probe.close()
    except sqlite3.OperationalError as exc:
        raise FTSUnavailableError(
            "this Python's SQLite build has no FTS5 extension, which `cb search` "
            "needs. Install company-brain under a Python that includes it "
            "(python.org, Homebrew and uv-managed Pythons all do)."
        ) from exc


def _check_is_vault(vault_path: Path) -> None:
    if not vault_path.is_dir():
        raise VaultNotFoundError(f"{vault_path} does not exist or is not a directory")
    if not (vault_path / "_system" / "PROFILE.md").is_file():
        raise VaultNotFoundError(
            f"{vault_path} does not look like a company-brain vault "
            f"(missing _system/PROFILE.md)"
        )


def _fingerprint(vault_path: Path) -> str:
    """Hash of every node file's relative path, mtime and size, plus the
    profile file and the index schema version. Cheap: stat only, no reads."""

    h = hashlib.sha256()
    h.update(f"schema={INDEX_SCHEMA_VERSION}\n".encode())
    tracked = [vault_path / "_system" / "PROFILE.md", *iter_node_files(vault_path)]
    for path in tracked:
        st = path.stat()
        rel = path.relative_to(vault_path).as_posix()
        h.update(f"{rel}\0{st.st_mtime_ns}\0{st.st_size}\n".encode())
    return h.hexdigest()


def _try_open_existing(db_path: Path, fingerprint: str) -> sqlite3.Connection | None:
    try:
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT value FROM meta WHERE key = 'fingerprint'").fetchone()
    except sqlite3.Error:
        return None
    if row is None or row[0] != fingerprint:
        conn.close()
        return None
    return conn


def _rebuild_to_file(vault_path: Path, db_path: Path, fingerprint: str) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{INDEX_FILENAME}.", suffix=".tmp", dir=db_path.parent
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        conn = sqlite3.connect(tmp_path)
        try:
            _populate(conn, vault_path, fingerprint)
        finally:
            conn.close()
        os.replace(tmp_path, db_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


_DDL = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE nodes (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    namespace TEXT,
    title TEXT,
    summary TEXT,
    path TEXT NOT NULL,
    confidence REAL,
    verified_at TEXT,
    valid_from TEXT,
    valid_until TEXT,
    auto_inject INTEGER NOT NULL DEFAULT 0,
    source_kind TEXT,
    frontmatter TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE edges (
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    type TEXT NOT NULL,
    weight REAL,
    note TEXT
);
CREATE INDEX edges_source ON edges(source);
CREATE INDEX edges_target ON edges(target);
CREATE VIRTUAL TABLE nodes_fts USING fts5(
    id UNINDEXED,
    title,
    summary,
    tags,
    applicable_when,
    body,
    tokenize = 'porter unicode61'
);
"""


def _populate(conn: sqlite3.Connection, vault_path: Path, fingerprint: str) -> None:
    vault = load_vault(vault_path)
    conn.executescript(_DDL)
    built_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    conn.executemany(
        "INSERT INTO meta (key, value) VALUES (?, ?)",
        [
            ("schema_version", INDEX_SCHEMA_VERSION),
            ("cb_version", __version__),
            ("built_at", built_at),
            ("fingerprint", fingerprint),
            ("profile", vault.profile_name or ""),
        ],
    )

    seen: set[str] = set()
    for node in vault.nodes:
        # Nodes without an id, or duplicate ids, are validator errors; skip
        # them here rather than crash. `cb validate` reports them.
        if not node.id or node.id in seen:
            continue
        seen.add(node.id)
        fm = node.frontmatter
        tags = fm.get("tags") or []
        tags_text = " ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags)
        confidence = fm.get("confidence")
        conn.execute(
            "INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                node.id,
                node.type,
                _str_or_none(fm.get("namespace")),
                _str_or_none(fm.get("title")),
                _str_or_none(fm.get("summary")),
                node.path.as_posix(),
                float(confidence) if isinstance(confidence, (int, float)) else None,
                _str_or_none(fm.get("verified_at")),
                _iso_or_none(fm.get("valid_from")),
                _iso_or_none(fm.get("valid_until")),
                1 if fm.get("auto_inject") is True else 0,
                _str_or_none(fm.get("source_kind")),
                json.dumps(_jsonable(fm), sort_keys=True),
                node.body,
            ),
        )
        conn.execute(
            "INSERT INTO nodes_fts (id, title, summary, tags, applicable_when, body) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                node.id,
                str(fm.get("title") or ""),
                str(fm.get("summary") or ""),
                tags_text,
                str(fm.get("applicable_when") or ""),
                node.body,
            ),
        )
        conn.executemany(
            "INSERT INTO edges VALUES (?, ?, ?, ?, ?)",
            [(node.id, e.target, e.type, e.weight, e.note) for e in node.edges],
        )
    conn.commit()


def _stats(
    conn: sqlite3.Connection, db_path: Path, *, in_memory: bool, rebuilt: bool
) -> IndexStats:
    built_at = conn.execute("SELECT value FROM meta WHERE key = 'built_at'").fetchone()[0]
    node_count = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
    edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
    return IndexStats(
        path=":memory:" if in_memory else str(db_path),
        in_memory=in_memory,
        rebuilt=rebuilt,
        built_at=built_at,
        node_count=node_count,
        edge_count=edge_count,
    )


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def build_match_expression(query: str, *, all_terms: bool = False) -> str:
    """Turn a natural-language query into a safe FTS5 MATCH expression.

    Every term becomes a quoted FTS5 string, so punctuation can never be
    read as query syntax. A whitespace-separated word that tokenizes into
    several parts (``510(k)``, ``cart-based``, ``7-day``) becomes an exact
    phrase (``"510 k"``) rather than loose parts. Single-word stopwords are
    dropped. Terms are OR-ed by default (BM25 ranks nodes that match more
    terms higher); ``all_terms`` AND-s them instead.
    """

    terms: list[str] = []
    for chunk in query.split():
        parts = [p.lower() for p in _TOKEN_RE.findall(chunk)]
        if not parts:
            continue
        if len(parts) == 1 and parts[0] in _STOPWORDS:
            continue
        terms.append(" ".join(parts))
    if not terms:
        raise EmptyQueryError(
            f"query {query!r} has no searchable terms after removing stopwords"
        )
    unique = list(dict.fromkeys(terms))
    joiner = " AND " if all_terms else " OR "
    return joiner.join(f'"{t}"' for t in unique)


# "Valid on :as_of" for the node aliased ``n``: the rule documented in
# company_brain.temporal, in SQL. ISO dates compare correctly as text.
# A supersession counts from either direction (A supersedes B, or B
# superseded_by A) and takes effect at the successor's valid_from, or at
# once when it has none.
_VALID_AT_SQL = """(
    (n.valid_from IS NULL OR n.valid_from <= :as_of)
    AND (n.valid_until IS NULL OR n.valid_until > :as_of)
    AND NOT EXISTS (
        SELECT 1 FROM edges e JOIN nodes s ON s.id = e.source
        WHERE e.target = n.id AND e.type = 'supersedes'
          AND (s.valid_from IS NULL OR s.valid_from <= :as_of))
    AND NOT EXISTS (
        SELECT 1 FROM edges e JOIN nodes s ON s.id = e.target
        WHERE e.source = n.id AND e.type = 'superseded_by'
          AND (s.valid_from IS NULL OR s.valid_from <= :as_of))
)"""


def search(
    vault_path: Path,
    query: str,
    *,
    type_name: str | None = None,
    namespace: str | None = None,
    limit: int = 10,
    all_terms: bool = False,
    as_of: date | None = None,
    current_only: bool = False,
    rebuild: bool = False,
) -> dict[str, Any]:
    """Ranked full-text search over the vault.

    Returns ``{"query", "match", "as_of", "count", "index", "results"}``.
    Each result carries the node's id, title, type, namespace, summary,
    path, confidence, verified_at, valid_from, valid_until, ``current``
    (valid on ``as_of``, default today; see :mod:`company_brain.temporal`),
    a BM25 ``score`` (higher is better) and a short ``snippet``.

    Current nodes rank ahead of superseded or ended ones, so history stays
    findable without outranking what holds now. ``current_only`` drops the
    rest; with ``as_of`` set to a past date it answers "what held then".
    """

    match = build_match_expression(query, all_terms=all_terms)
    day = (as_of or date.today()).isoformat()
    conn, stats = open_index(vault_path, rebuild=rebuild)
    try:
        weights = ", ".join(str(w) for w in _BM25_WEIGHTS)
        sql = f"""
            SELECT n.id, n.title, n.type, n.namespace, n.summary, n.path,
                   n.confidence, n.verified_at, n.valid_from, n.valid_until,
                   {_VALID_AT_SQL} AS current,
                   bm25(nodes_fts, {weights}) AS rank,
                   snippet(nodes_fts, -1, '[', ']', '…', 12) AS snippet
            FROM nodes_fts
            JOIN nodes n ON n.id = nodes_fts.id
            WHERE nodes_fts MATCH :match
        """
        params: dict[str, Any] = {"match": match, "as_of": day, "limit": max(1, limit)}
        if type_name is not None:
            sql += " AND n.type = :type"
            params["type"] = type_name
        if namespace is not None:
            sql += " AND n.namespace = :namespace"
            params["namespace"] = namespace
        if current_only:
            sql += " AND current = 1"
        sql += " ORDER BY current DESC, rank, n.id LIMIT :limit"
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    results = [
        {
            "id": r[0],
            "title": r[1],
            "type": r[2],
            "namespace": r[3],
            "summary": r[4],
            "path": r[5],
            "confidence": r[6],
            "verified_at": r[7],
            "valid_from": r[8],
            "valid_until": r[9],
            "current": bool(r[10]),
            # SQLite's bm25() is lower-is-better (negative); flip the sign so
            # consumers can read "higher score = more relevant".
            "score": round(-r[11], 4),
            "snippet": r[12],
        }
        for r in rows
    ]
    return {
        "query": query,
        "match": match,
        "as_of": day,
        "count": len(results),
        "index": stats.to_dict(),
        "results": results,
    }


# ---------------------------------------------------------------------------
# Graph walk
# ---------------------------------------------------------------------------


def neighbors(
    vault_path: Path,
    node_id: str,
    *,
    depth: int = 1,
    direction: str = "both",
    edge_types: list[str] | None = None,
    as_of: date | None = None,
    rebuild: bool = False,
) -> dict[str, Any]:
    """Breadth-first walk over typed edges from ``node_id``.

    Every node in the answer carries ``current`` (valid on ``as_of``,
    default today). The walk itself crosses superseded nodes, so history
    stays reachable ("what did this replace?").

    ``direction`` is ``out`` (follow edges this node declares), ``in``
    (follow edges pointing at it) or ``both``. ``edge_types`` limits the
    walk to those edge types. ``depth`` is capped at
    :data:`MAX_NEIGHBOR_DEPTH`; past that, the answer is usually "most of
    the vault" and the caller should narrow the question instead.

    Each reached node is reported once, at its shortest distance, with the
    edge that first reached it. Edges whose target does not resolve to a
    node are listed under ``dangling_edges`` rather than silently dropped.
    """

    if direction not in ("out", "in", "both"):
        raise ValueError(f"direction must be 'out', 'in' or 'both', not {direction!r}")
    if depth < 1 or depth > MAX_NEIGHBOR_DEPTH:
        raise ValueError(f"depth must be between 1 and {MAX_NEIGHBOR_DEPTH}")

    conn, stats = open_index(vault_path, rebuild=rebuild)
    try:
        day = (as_of or date.today()).isoformat()
        start = _node_row(conn, node_id, day)
        if start is None:
            raise UnknownNodeError(f"node id '{node_id}' not found in vault at {vault_path}")

        type_filter = ""
        type_params: list[str] = []
        if edge_types:
            type_filter = f" AND type IN ({', '.join('?' for _ in edge_types)})"
            type_params = list(edge_types)

        visited: dict[str, dict[str, Any]] = {}
        dangling: list[dict[str, Any]] = []
        queue: deque[tuple[str, int]] = deque([(node_id, 0)])
        seen = {node_id}

        while queue:
            current, dist = queue.popleft()
            if dist >= depth:
                continue
            steps: list[tuple[str, str, str, float, str | None]] = []
            if direction in ("out", "both"):
                for target, etype, weight, note in conn.execute(
                    "SELECT target, type, weight, note FROM edges WHERE source = ?"
                    + type_filter,
                    [current, *type_params],
                ):
                    steps.append((target, "out", etype, weight, note))
            if direction in ("in", "both"):
                for source, etype, weight, note in conn.execute(
                    "SELECT source, type, weight, note FROM edges WHERE target = ?"
                    + type_filter,
                    [current, *type_params],
                ):
                    steps.append((source, "in", etype, weight, note))

            for other, way, etype, weight, note in sorted(steps, key=lambda s: (s[0], s[2])):
                row = _node_row(conn, other, day)
                if row is None:
                    dangling.append(
                        {"from": current, "to": other, "type": etype, "direction": way}
                    )
                    continue
                if other in seen:
                    continue
                seen.add(other)
                visited[other] = {
                    **row,
                    "distance": dist + 1,
                    "via": {
                        "from": current,
                        "direction": way,
                        "type": etype,
                        "weight": weight,
                        "note": note,
                    },
                }
                queue.append((other, dist + 1))
    finally:
        conn.close()

    reached = sorted(visited.values(), key=lambda n: (n["distance"], n["id"]))
    return {
        "start": start,
        "as_of": day,
        "depth": depth,
        "direction": direction,
        "edge_types": edge_types or [],
        "count": len(reached),
        "index": stats.to_dict(),
        "nodes": reached,
        "dangling_edges": dangling,
    }


def _node_row(conn: sqlite3.Connection, node_id: str, as_of: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT n.id, n.title, n.type, n.namespace, n.summary, n.path, n.confidence, "
        f"{_VALID_AT_SQL} FROM nodes n WHERE n.id = :id",
        {"id": node_id, "as_of": as_of},
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row[0],
        "title": row[1],
        "type": row[2],
        "namespace": row[3],
        "summary": row[4],
        "path": row[5],
        "confidence": row[6],
        "current": bool(row[7]),
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _iso_or_none(value: Any) -> str | None:
    """A date field as YYYY-MM-DD, or None when absent or unparseable (the
    validator reports bad dates; the index just ignores them)."""

    parsed = coerce_date(value)
    return parsed.isoformat() if parsed else None


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat") and not isinstance(value, str):
        return value.isoformat()
    return str(value)


def _jsonable(value: Any) -> Any:
    if hasattr(value, "isoformat") and not isinstance(value, str):
        return value.isoformat()
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return value
