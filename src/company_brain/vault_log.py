"""The vault log: ``<vault>/_system/LOG.md``.

An append-only, chronological record of what happened to the vault and
when: sources ingested, intake sessions, query answers filed back, lint
passes, repairs, decay runs. ``INDEX.md`` says what the vault contains;
``LOG.md`` says how it got that way, so an agent picking up a vault can
see what was done recently without reading git history.

Each entry starts with one parseable heading line::

    ## [2026-12-01] ingest | Q3 board deck

followed by an optional ``Nodes:`` line listing the node ids touched and
an optional free-text note. ``grep '^## \\[' _system/LOG.md | tail -5``
shows the last five entries.

The log is committed with the vault (it's history, not a cache). It lives
in ``_system/`` so the node loader never mistakes it for a node; ``cb
scaffold --force`` only rewrites the files it generates and leaves it alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

LOG_FILENAME = "LOG.md"

# Suggested kinds. Not enforced beyond the shape check, so a vault can add
# its own (e.g. "board-meeting"), but the skills use these.
KNOWN_KINDS = ("ingest", "intake", "query", "lint", "repair", "decay", "decision", "note")

_KIND_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_HEADING_RE = re.compile(r"^## \[(\d{4}-\d{2}-\d{2})\] ([a-z][a-z0-9-]*) \| (.+)$")
_NODES_RE = re.compile(r"^Nodes: (.*)$")

_HEADER = """# Vault log

Append-only record of what happened to this vault, oldest first. Written by \
`cb log add` and by the company-brain skills; `cb log show` reads it. Don't \
rewrite past entries; add a new one instead.
"""


class LogError(ValueError):
    """Bad input for a log entry (empty title, malformed kind)."""


@dataclass
class LogEntry:
    date: str
    kind: str
    title: str
    nodes: list[str] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "kind": self.kind,
            "title": self.title,
            "nodes": self.nodes,
            "note": self.note,
        }


def log_path(vault_path: Path) -> Path:
    return vault_path / "_system" / LOG_FILENAME


def append_entry(
    vault_path: Path,
    kind: str,
    title: str,
    *,
    nodes: list[str] | None = None,
    note: str | None = None,
    today: date | None = None,
) -> LogEntry:
    """Append one entry to the vault log, creating the file if needed."""

    kind = kind.strip().lower()
    if not _KIND_RE.match(kind):
        raise LogError(
            f"kind {kind!r} must be lowercase letters, digits and hyphens "
            f"(e.g. {', '.join(KNOWN_KINDS)})"
        )
    # Collapse to one line: the heading must stay parseable.
    title = " ".join(title.split())
    if not title:
        raise LogError("title must not be empty")
    node_ids = [n.strip() for n in (nodes or []) if n and n.strip()]
    # A note line that looks like an entry heading would split the entry on
    # the next read; escape it so it renders the same but doesn't parse.
    note_text = "\n".join(
        "\\" + line if _HEADING_RE.match(line) else line
        for line in (note or "").strip().splitlines()
    )
    entry = LogEntry(
        date=(today or date.today()).isoformat(),
        kind=kind,
        title=title,
        nodes=node_ids,
        note=note_text,
    )

    path = log_path(vault_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.is_file() else _HEADER
    if not existing.endswith("\n"):
        existing += "\n"
    path.write_text(existing + "\n" + _render_entry(entry), encoding="utf-8")
    return entry


def read_entries(
    vault_path: Path, *, limit: int | None = None, kind: str | None = None
) -> list[LogEntry]:
    """Parse the log. Returns entries oldest first; ``limit`` keeps the newest N."""

    path = log_path(vault_path)
    if not path.is_file():
        return []
    entries: list[LogEntry] = []
    current: LogEntry | None = None
    note_lines: list[str] = []

    def finish() -> None:
        if current is not None:
            current.note = "\n".join(note_lines).strip()
            entries.append(current)

    for line in path.read_text(encoding="utf-8").splitlines():
        heading = _HEADING_RE.match(line)
        if heading:
            finish()
            current = LogEntry(date=heading[1], kind=heading[2], title=heading[3].strip())
            note_lines = []
            continue
        if current is None:
            continue  # file header
        nodes_line = _NODES_RE.match(line)
        if nodes_line and not current.nodes and not any(s.strip() for s in note_lines):
            current.nodes = [n.strip().strip("`") for n in nodes_line[1].split(",") if n.strip()]
            continue
        note_lines.append(line)
    finish()

    if kind is not None:
        entries = [e for e in entries if e.kind == kind]
    if limit is not None:
        entries = entries[-limit:] if limit > 0 else []
    return entries


def _render_entry(entry: LogEntry) -> str:
    lines = [f"## [{entry.date}] {entry.kind} | {entry.title}"]
    if entry.nodes or entry.note:
        lines.append("")
    if entry.nodes:
        lines.append("Nodes: " + ", ".join(f"`{n}`" for n in entry.nodes))
    if entry.note:
        if entry.nodes:
            lines.append("")
        lines.append(entry.note)
    return "\n".join(lines) + "\n"
