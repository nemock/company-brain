"""Tests for the stdio MCP server (`cb mcp serve`)."""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from company_brain import __version__
from company_brain.cli import app
from company_brain.index import index_path
from company_brain.mcp_server import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    SUPPORTED_PROTOCOL_VERSIONS,
    TOOLS,
    Server,
    serve,
)

REPO_ROOT = Path(__file__).parent.parent
MEDDEV_VAULT = REPO_ROOT / "examples" / "meddev-fictional"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    dest = tmp_path / "meddev"
    shutil.copytree(MEDDEV_VAULT, dest)
    stale = index_path(dest)
    if stale.exists():
        stale.unlink()
    return dest


@pytest.fixture
def server(vault: Path) -> Server:
    return Server(vault)


def _request(method: str, params: dict | None = None, msg_id: int = 1) -> dict:
    msg: dict = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def _call(server: Server, name: str, arguments: dict | None = None) -> dict:
    params: dict = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    return server.handle(_request("tools/call", params))


def _payload(response: dict) -> dict:
    result = response["result"]
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


def test_initialize_echoes_supported_version(server: Server) -> None:
    resp = server.handle(_request("initialize", {"protocolVersion": "2025-06-18"}))
    result = resp["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"] == {"name": "company-brain", "version": __version__}
    assert "auto_inject_only" in result["instructions"]


def test_initialize_unknown_version_gets_newest(server: Server) -> None:
    resp = server.handle(_request("initialize", {"protocolVersion": "1999-01-01"}))
    assert resp["result"]["protocolVersion"] == SUPPORTED_PROTOCOL_VERSIONS[0]


def test_notifications_get_no_response(server: Server) -> None:
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_client_responses_are_ignored(server: Server) -> None:
    assert server.handle({"jsonrpc": "2.0", "id": 9, "result": {}}) is None


def test_ping(server: Server) -> None:
    assert server.handle(_request("ping"))["result"] == {}


def test_unknown_method(server: Server) -> None:
    assert server.handle(_request("resources/list"))["error"]["code"] == METHOD_NOT_FOUND


@pytest.mark.parametrize(
    "message",
    [{"id": 1, "method": "ping"}, {"jsonrpc": "1.0", "id": 1, "method": "ping"}, "ping", 42],
)
def test_malformed_messages(server: Server, message: object) -> None:
    assert server.handle(message)["error"]["code"] == INVALID_REQUEST


def test_batch_requests(server: Server) -> None:
    responses = server.handle(
        [_request("ping", msg_id=1), {"jsonrpc": "2.0", "method": "x"}, _request("ping", msg_id=2)]
    )
    assert [r["id"] for r in responses] == [1, 2]
    assert server.handle([])["error"]["code"] == INVALID_REQUEST


# ---------------------------------------------------------------------------
# tools/list
# ---------------------------------------------------------------------------


def test_tools_list(server: Server) -> None:
    tools = server.handle(_request("tools/list"))["result"]["tools"]
    assert [t["name"] for t in tools] == [
        "search", "get_node", "neighbors", "list_nodes", "describe_profile", "recent_log",
    ]
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object"
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["description"]


def test_no_tool_accepts_a_path() -> None:
    for tool in TOOLS:
        assert "path" not in tool.input_schema.get("properties", {})


# ---------------------------------------------------------------------------
# tools/call
# ---------------------------------------------------------------------------


def test_search_tool(server: Server) -> None:
    data = _payload(_call(server, "search", {"query": "pediatric", "type": "pillar", "limit": 3}))
    assert data["results"]
    assert all(r["type"] == "pillar" for r in data["results"])
    assert len(data["results"]) <= 3


def test_get_node_tool(server: Server) -> None:
    data = _payload(_call(server, "get_node", {"id": "pillar-no-pediatric-use"}))
    assert data["id"] == "pillar-no-pediatric-use"
    assert "edges_inbound" in data


def test_neighbors_tool(server: Server) -> None:
    data = _payload(
        _call(
            server,
            "neighbors",
            {
                "id": "source-fda-510k-summary-K231234-cardiotrace",
                "direction": "in",
                "edge_types": ["derived_from"],
                "depth": 2,
            },
        )
    )
    assert data["count"] > 0


def test_list_nodes_tool(server: Server) -> None:
    data = _payload(_call(server, "list_nodes", {"auto_inject_only": True}))
    assert data["count"] == len(data["nodes"]) > 0
    assert all(n["auto_inject"] is True for n in data["nodes"])


def test_describe_profile_tool(server: Server) -> None:
    data = _payload(_call(server, "describe_profile"))
    assert data["name"] == "medical-device"


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("get_node", {"id": "does-not-exist"}),
        ("search", {"query": "the of and"}),
        ("neighbors", {"id": "does-not-exist"}),
    ],
)
def test_tool_failures_are_tool_results(server: Server, name: str, arguments: dict) -> None:
    result = _call(server, name, arguments)["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"].startswith("error:")


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("nope", {}),
        ("search", {}),
        ("search", {"query": 5}),
        ("search", {"query": "pad", "limit": 0}),
        ("search", {"query": "pad", "limit": True}),
        ("search", {"query": "pad", "path": "/etc"}),
        ("neighbors", {"id": "x", "depth": 9}),
        ("neighbors", {"id": "x", "direction": "up"}),
        ("neighbors", {"id": "x", "edge_types": "derived_from"}),
        ("list_nodes", {"auto_inject_only": "yes"}),
    ],
)
def test_bad_arguments_are_protocol_errors(server: Server, name: str, arguments: dict) -> None:
    assert _call(server, name, arguments)["error"]["code"] == INVALID_PARAMS


def test_unexpected_exception_is_internal_error(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    import company_brain.mcp_server as mod

    def boom(vault: Path, args: dict) -> None:
        raise RuntimeError("boom")

    original = mod._TOOLS_BY_NAME["ping_test"] = mod.Tool(
        name="ping_test", description="x", input_schema={"type": "object"}, handler=boom
    )
    try:
        assert _call(server, "ping_test")["error"]["code"] == INTERNAL_ERROR
    finally:
        del mod._TOOLS_BY_NAME[original.name]


# ---------------------------------------------------------------------------
# stdio loop
# ---------------------------------------------------------------------------


def test_serve_round_trip(vault: Path) -> None:
    lines = [
        json.dumps(_request("initialize", {"protocolVersion": "2025-06-18"}, msg_id=1)),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        "",
        "{not json",
        json.dumps(_request("tools/call", {"name": "search", "arguments": {"query": "pad"}}, 2)),
    ]
    out = io.StringIO()
    serve(vault, stdin=io.StringIO("\n".join(lines) + "\n"), stdout=out)
    responses = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r.get("id") for r in responses] == [1, None, 2]
    assert responses[1]["error"]["code"] == PARSE_ERROR
    assert responses[2]["result"]["isError"] is False


def test_cli_rejects_non_vault(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["mcp", "serve", "--path", str(tmp_path)])
    assert result.exit_code == 2
