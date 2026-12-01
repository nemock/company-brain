"""A read-only MCP server for one vault (``cb mcp serve``).

Exposes the query surface (search, get-node, neighbors, list-nodes, recent-log,
describe-profile) as MCP tools so any MCP client (Claude Desktop, Claude
Code, Cursor, Zed and others) can query a vault without a shell.

Transport is stdio: newline-delimited JSON-RPC 2.0 on stdin/stdout, as the
MCP spec defines it. This module implements the handful of methods a
tools-only server needs (``initialize``, ``ping``, ``tools/list``,
``tools/call``) on the standard library, so company-brain takes on no new
dependency. Diagnostics go to stderr; stdout carries protocol messages only.

The vault path is fixed when the server starts. No tool takes a path, so a
client can't point the server at anything else, and no tool writes. (The
one file written is the derived, gitignored ``_system/cb-index.sqlite``.)
"""

from __future__ import annotations

import json
import sys
from datetime import date
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from . import __version__
from .index import MAX_NEIGHBOR_DEPTH, SearchIndexError, neighbors, search
from .intake_helpers import ProfileLookupError, describe_profile
from .query_helpers import NodeNotFoundError, get_node, list_nodes
from .vault import VaultNotFoundError
from .vault_log import read_entries

SERVER_NAME = "company-brain"

# Protocol revisions whose tools surface this server implements. When the
# client asks for one of these we answer with the same revision; otherwise
# we answer with the newest and let the client decide (spec behavior).
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

# JSON-RPC error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

INSTRUCTIONS = """\
This server answers questions from a company-brain vault: typed markdown nodes \
(pillars, decisions, sources, products, competitors, ...) joined by typed edges.

How to answer well:
1. Call list_nodes with auto_inject_only=true first. Those pillars are the \
company's governing principles (including non-goals); apply any whose \
applicable_when matches the question.
2. Call search with the question's key nouns to find candidate nodes.
3. Call get_node on the best candidates for the full body and edges both ways; \
use neighbors for multi-hop walks (e.g. direction=in, edge_types=[derived_from] \
to find everything that rests on a source).
4. Cite node ids in square brackets for every load-bearing claim. Flag \
confidence below 0.5, stale verified_at dates, and contradicts edges. Say so \
when the vault does not contain the answer rather than guessing.

Claims derived from founder-vision, strategic-thesis or domain-expertise \
sources are bets, not measurements; say which kind each claim is.

Knowledge changes over time. A node with current=false was superseded by a \
newer node or its valid_until has passed: answer from the current node, and \
mention the older one only as history ("until March we said X"). For "what \
did we believe on date D", pass as_of=D with current_only=true."""


class ToolError(Exception):
    """A tool ran but could not answer (bad id, empty query...). Reported to
    the client as a tool result with ``isError: true``, per the spec, so the
    model can read the message and correct itself."""


class _InvalidParams(Exception):
    """Arguments don't match the tool's input schema."""


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[Path, dict[str, Any]], Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        }


# ---------------------------------------------------------------------------
# Tool handlers
# ---------------------------------------------------------------------------


def _search(vault: Path, args: dict[str, Any]) -> Any:
    return search(
        vault,
        _required_str(args, "query"),
        type_name=_optional_str(args, "type"),
        namespace=_optional_str(args, "namespace"),
        limit=_optional_int(args, "limit", default=10, minimum=1, maximum=50),
        all_terms=_optional_bool(args, "all_terms"),
        as_of=_optional_date(args, "as_of"),
        current_only=_optional_bool(args, "current_only"),
    )


def _get_node(vault: Path, args: dict[str, Any]) -> Any:
    return get_node(vault, _required_str(args, "id"))


def _neighbors(vault: Path, args: dict[str, Any]) -> Any:
    edge_types = args.get("edge_types")
    if edge_types is not None and (
        not isinstance(edge_types, list) or not all(isinstance(t, str) for t in edge_types)
    ):
        raise _InvalidParams("edge_types must be a list of strings")
    direction = _optional_str(args, "direction") or "both"
    if direction not in ("out", "in", "both"):
        raise _InvalidParams("direction must be 'out', 'in' or 'both'")
    return neighbors(
        vault,
        _required_str(args, "id"),
        depth=_optional_int(args, "depth", default=1, minimum=1, maximum=MAX_NEIGHBOR_DEPTH),
        direction=direction,
        edge_types=edge_types or None,
        as_of=_optional_date(args, "as_of"),
    )


def _list_nodes(vault: Path, args: dict[str, Any]) -> Any:
    nodes = list_nodes(
        vault,
        type_name=_optional_str(args, "type"),
        namespace=_optional_str(args, "namespace"),
        auto_inject_only=_optional_bool(args, "auto_inject_only"),
        source_kind=_optional_str(args, "source_kind"),
        current_only=_optional_bool(args, "current_only"),
        as_of=_optional_date(args, "as_of"),
    )
    return {"count": len(nodes), "nodes": nodes}


def _describe_profile(vault: Path, args: dict[str, Any]) -> Any:
    return describe_profile(vault_path=vault)


def _recent_log(vault: Path, args: dict[str, Any]) -> Any:
    entries = read_entries(
        vault,
        limit=_optional_int(args, "limit", default=10, minimum=1, maximum=100),
        kind=_optional_str(args, "kind"),
    )
    return {"count": len(entries), "entries": [e.to_dict() for e in entries]}


_STR = {"type": "string"}

TOOLS: tuple[Tool, ...] = (
    Tool(
        name="search",
        description=(
            "Ranked full-text search (BM25) over node titles, summaries, tags, "
            "applicable_when and bodies. Returns the best-matching nodes with id, "
            "title, type, summary, confidence, verified_at, a relevance score "
            "(higher is better), a snippet, and `current` (false when superseded or "
            "ended; current nodes rank first). Use short noun phrases, not whole "
            "sentences; run several searches for a broad question."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {**_STR, "description": "Search terms, e.g. 'pad adhesion failure'."},
                "type": {**_STR, "description": "Only nodes of this type (e.g. 'decision')."},
                "namespace": {**_STR, "description": "Only nodes in this namespace."},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "description": "Maximum results (default 10).",
                },
                "all_terms": {
                    "type": "boolean",
                    "description": "Require every term to match (default: any term).",
                },
                "current_only": {
                    "type": "boolean",
                    "description": "Drop nodes superseded, ended or not yet valid on as_of.",
                },
                "as_of": {
                    **_STR,
                    "description": "YYYY-MM-DD reference date for `current` (default today). With current_only, answers what held on that date.",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=_search,
    ),
    Tool(
        name="get_node",
        description=(
            "One node in full: frontmatter, markdown body, outbound edges, and the "
            "inbound edges other nodes point at it."
        ),
        input_schema={
            "type": "object",
            "properties": {"id": {**_STR, "description": "Node id, e.g. 'pillar-no-pediatric-use'."}},
            "required": ["id"],
            "additionalProperties": False,
        },
        handler=_get_node,
    ),
    Tool(
        name="neighbors",
        description=(
            "Walk typed edges from one node up to 3 hops. Each reached node appears "
            "once, at its shortest distance, with the edge that reached it. Edge "
            "types: derived_from, supports, contradicts, depends_on, part_of, "
            "preceded_by, followed_by, supersedes, superseded_by, related_to, "
            "authored_by, tagged_with."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "id": {**_STR, "description": "Node id to start from."},
                "depth": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_NEIGHBOR_DEPTH,
                    "description": "Hops to walk (default 1).",
                },
                "direction": {
                    "type": "string",
                    "enum": ["out", "in", "both"],
                    "description": (
                        "'out' follows edges this node declares, 'in' follows edges "
                        "pointing at it (default 'both')."
                    ),
                },
                "edge_types": {
                    "type": "array",
                    "items": _STR,
                    "description": "Only follow these edge types.",
                },
                "as_of": {
                    **_STR,
                    "description": "YYYY-MM-DD reference date for `current` (default today). With current_only, answers what held on that date.",
                },
            },
            "required": ["id"],
            "additionalProperties": False,
        },
        handler=_neighbors,
    ),
    Tool(
        name="list_nodes",
        description=(
            "Summaries of every node matching the filters (AND), sorted by id. Use "
            "auto_inject_only=true to load the governing pillars before answering, "
            "or a type filter for questions about a kind of node ('all competitors')."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "type": {**_STR, "description": "Node type, e.g. 'competitor'."},
                "namespace": _STR,
                "auto_inject_only": {
                    "type": "boolean",
                    "description": "Only the auto-inject pillars.",
                },
                "source_kind": {
                    **_STR,
                    "description": "For sources, e.g. 'customer-interview'.",
                },
                "current_only": {
                    "type": "boolean",
                    "description": "Drop nodes superseded, ended or not yet valid on as_of.",
                },
                "as_of": {
                    **_STR,
                    "description": "YYYY-MM-DD reference date for `current` (default today). With current_only, answers what held on that date.",
                },
            },
            "additionalProperties": False,
        },
        handler=_list_nodes,
    ),
    Tool(
        name="describe_profile",
        description=(
            "The vault's industry profile and the node types it activates. Tells you "
            "which kinds of nodes can exist at all (e.g. IFUs only in medical-device vaults)."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_describe_profile,
    ),
    Tool(
        name="recent_log",
        description=(
            "The newest entries of the vault log (_system/LOG.md), oldest of them "
            "first: what was ingested, captured, repaired or filed back, and when. "
            "Kinds include ingest, intake, query, lint, repair, decay, decision."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "How many recent entries (default 10).",
                },
                "kind": {**_STR, "description": "Only entries of this kind."},
            },
            "additionalProperties": False,
        },
        handler=_recent_log,
    ),
)

_TOOLS_BY_NAME = {t.name: t for t in TOOLS}

# Exceptions that mean "the tool ran, the answer is an error message".
_TOOL_ERRORS = (
    ToolError,
    SearchIndexError,
    NodeNotFoundError,
    ProfileLookupError,
    VaultNotFoundError,
    ValueError,
)


def _required_str(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _InvalidParams(f"'{key}' is required and must be a non-empty string")
    return value


def _optional_str(args: dict[str, Any], key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _InvalidParams(f"'{key}' must be a string")
    return value


def _optional_date(args: dict[str, Any], key: str) -> date | None:
    value = _optional_str(args, key)
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise _InvalidParams(f"'{key}' must be a date, YYYY-MM-DD") from exc


def _optional_bool(args: dict[str, Any], key: str) -> bool:
    value = args.get(key, False)
    if not isinstance(value, bool):
        raise _InvalidParams(f"'{key}' must be a boolean")
    return value


def _optional_int(
    args: dict[str, Any], key: str, *, default: int, minimum: int, maximum: int
) -> int:
    value = args.get(key, default)
    # bool is a subclass of int; reject it explicitly.
    if not isinstance(value, int) or isinstance(value, bool):
        raise _InvalidParams(f"'{key}' must be an integer")
    if not minimum <= value <= maximum:
        raise _InvalidParams(f"'{key}' must be between {minimum} and {maximum}")
    return value


# ---------------------------------------------------------------------------
# JSON-RPC dispatch
# ---------------------------------------------------------------------------


class Server:
    def __init__(self, vault_path: Path) -> None:
        self.vault_path = vault_path

    def handle(self, message: Any) -> Any | None:
        """Handle one decoded JSON-RPC message (or batch). Returns the response
        to write, or ``None`` when nothing should be written (notifications)."""

        if isinstance(message, list):
            if not message:
                return _error(None, INVALID_REQUEST, "empty batch")
            responses = [r for r in (self._handle_one(m) for m in message) if r is not None]
            return responses or None
        return self._handle_one(message)

    def _handle_one(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "not a JSON-RPC 2.0 message")
        method = message.get("method")
        msg_id = message.get("id")
        is_notification = "id" not in message

        if not isinstance(method, str):
            if "result" in message or "error" in message or is_notification:
                # A response from the client (we never send requests): ignore.
                return None
            return _error(msg_id, INVALID_REQUEST, "missing method")
        if is_notification:
            # notifications/initialized, notifications/cancelled, ...: nothing to say.
            return None

        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(msg_id, INVALID_PARAMS, "params must be an object")

        try:
            if method == "initialize":
                return _result(msg_id, self._initialize(params))
            if method == "ping":
                return _result(msg_id, {})
            if method == "tools/list":
                return _result(msg_id, {"tools": [t.to_dict() for t in TOOLS]})
            if method == "tools/call":
                return self._tools_call(msg_id, params)
            return _error(msg_id, METHOD_NOT_FOUND, f"method not found: {method}")
        except Exception as exc:  # noqa: BLE001 — never let one request kill the server
            print(f"company-brain mcp: internal error in {method}: {exc!r}", file=sys.stderr)
            return _error(msg_id, INTERNAL_ERROR, "internal error")

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        version = (
            requested if requested in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
        )
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
            "instructions": INSTRUCTIONS,
        }

    def _tools_call(self, msg_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        tool = _TOOLS_BY_NAME.get(name) if isinstance(name, str) else None
        if tool is None:
            return _error(msg_id, INVALID_PARAMS, f"unknown tool: {name}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _error(msg_id, INVALID_PARAMS, "arguments must be an object")
        allowed = set(tool.input_schema.get("properties", {}))
        unexpected = sorted(set(args) - allowed)
        if unexpected:
            return _error(msg_id, INVALID_PARAMS, f"unexpected arguments: {', '.join(unexpected)}")

        try:
            payload = tool.handler(self.vault_path, args)
        except _InvalidParams as exc:
            return _error(msg_id, INVALID_PARAMS, str(exc))
        except _TOOL_ERRORS as exc:
            return _result(
                msg_id, {"content": [{"type": "text", "text": f"error: {exc}"}], "isError": True}
            )
        text = json.dumps(payload, indent=2, default=str)
        return _result(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})


def _result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def serve(vault_path: Path, stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> None:
    """Run the stdio loop until stdin closes."""

    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    server = Server(vault_path)
    print(f"company-brain mcp: serving {vault_path}", file=sys.stderr)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response: Any = _error(None, PARSE_ERROR, "parse error")
        else:
            response = server.handle(message)
        if response is not None:
            stdout.write(json.dumps(response, separators=(",", ":"), default=str) + "\n")
            stdout.flush()
