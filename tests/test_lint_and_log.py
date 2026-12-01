"""Tests for the audit lint checks and the vault log (_system/LOG.md)."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from company_brain.cli import app
from company_brain.index import search
from company_brain.maintain import audit, decay, repair
from company_brain.mcp_server import Server
from company_brain.scaffold import LOG_MERGE_RULE, scaffold
from company_brain.vault_log import LogError, append_entry, log_path, read_entries

TODAY = date(2026, 12, 1)
runner = CliRunner()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return scaffold(tmp_path / "v", "default", today=TODAY, init_git=False).vault_path


_FOLDERS = {
    "pillar": "pillars",
    "decision": "decisions",
    "source": "sources",
    "persona": "entities/personas",
    "fact": "facts",
    "metric": "entities/metrics",
    "note": "notes",
}


def write_node(
    vault: Path,
    node_id: str,
    node_type: str,
    *,
    edges: list[dict] | None = None,
    body: str = "",
    verified_at: str = "2026-11-20",
    **extra: object,
) -> Path:
    fm = {
        "id": node_id,
        "title": node_id,
        "type": node_type,
        "namespace": "test",
        "summary": f"Summary of {node_id}.",
        "auto_inject": False,
        "confidence": 0.8,
        "verified_at": verified_at,
        "verified_by": "tester",
        "tags": [],
        "edges": edges or [],
        "related": [],
        "controlled_document": False,
        **extra,
    }
    path = vault / _FOLDERS[node_type] / f"{node_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{yaml.safe_dump(fm, sort_keys=False)}---\n\n{body}\n", encoding="utf-8")
    return path


def edge(target: str, edge_type: str = "derived_from", note: str | None = None) -> dict:
    out: dict = {"target": target, "type": edge_type, "weight": 0.8}
    if note:
        out["note"] = note
    return out


def findings(vault: Path, **kwargs: object) -> dict[str, list[str]]:
    report = audit(vault, today=TODAY, **kwargs)
    return {f.code: f.items for f in report.findings}


# ---------------------------------------------------------------------------
# Audit lint checks
# ---------------------------------------------------------------------------


def test_clean_vault_has_no_lint_findings(vault: Path) -> None:
    write_node(vault, "source-a", "source", source_kind="market-data")
    write_node(vault, "pillar-a", "pillar", edges=[edge("source-a")], body="See `source-a`.")
    codes = set(findings(vault))
    assert codes.isdisjoint(
        {
            "isolated-node",
            "unused-source",
            "no-provenance",
            "dangling-mention",
            "unlinked-mention",
            "open-contradiction",
            "review-due",
        }
    )


def test_isolated_node(vault: Path) -> None:
    write_node(vault, "persona-lonely", "persona")
    write_node(vault, "source-a", "source", source_kind="market-data")
    write_node(vault, "pillar-a", "pillar", edges=[edge("source-a")])
    assert findings(vault)["isolated-node"] == ["persona-lonely"]


def test_unused_source(vault: Path) -> None:
    write_node(vault, "source-used", "source", source_kind="market-data")
    write_node(vault, "source-unused", "source", source_kind="market-data")
    write_node(vault, "source-only-supported", "source", source_kind="market-data")
    write_node(
        vault,
        "pillar-a",
        "pillar",
        edges=[edge("source-used"), edge("source-only-supported", "supports")],
    )
    assert findings(vault)["unused-source"] == ["source-only-supported", "source-unused"]


def test_no_provenance_only_for_claim_types(vault: Path) -> None:
    write_node(vault, "source-a", "source", source_kind="market-data")
    write_node(vault, "decision-sourced", "decision", edges=[edge("source-a")])
    write_node(vault, "decision-unsourced", "decision", edges=[edge("source-a", "supports")])
    write_node(vault, "persona-a", "persona", edges=[edge("decision-sourced", "related_to")])
    assert findings(vault)["no-provenance"] == ["decision-unsourced (decision)"]


def test_dangling_mentions(vault: Path) -> None:
    body = (
        "Builds on `decision-999` and [[pillar-missing]].\n"
        "Plain words like `some-random-word` and `v2-launch` are not ids.\n"
        "```\nexample: `decision-in-code-block`\n```\n"
    )
    write_node(vault, "persona-a", "persona", body=body)
    items = findings(vault)["dangling-mention"]
    assert items == [
        "persona-a mentions `decision-999`, which is not a node",
        "persona-a mentions `pillar-missing`, which is not a node",
    ]


def test_markdown_links_resolve_by_target_not_label(vault: Path) -> None:
    write_node(vault, "source-a", "source", source_kind="market-data")
    write_node(
        vault,
        "pillar-a",
        "pillar",
        edges=[edge("source-a")],
        body=(
            "Per [`source-001`](../sources/source-a.md) and [the deck](../sources/source-a.md#Summary).\n"
            "Broken: [`decision-7`](../decisions/decision-gone.md). "
            "External: [`decision-x`](https://example.com/decision-x.md).\n"
        ),
    )
    found = findings(vault)
    assert found["dangling-mention"] == [
        "pillar-a mentions `decision-gone`, which is not a node"
    ]
    assert "unlinked-mention" not in found  # source-a is linked by an edge


def test_wikilink_forms_resolve(vault: Path) -> None:
    write_node(vault, "source-a", "source", source_kind="market-data")
    write_node(
        vault,
        "pillar-a",
        "pillar",
        edges=[edge("source-a")],
        body="See [[source-a|the source]], [[source-a#Summary]] and [[sources/source-a.md]].",
    )
    assert "dangling-mention" not in findings(vault)


def test_unlinked_mentions(vault: Path) -> None:
    write_node(vault, "source-a", "source", source_kind="market-data")
    write_node(vault, "pillar-a", "pillar", edges=[edge("source-a")])
    # Linked in the other direction: pillar-a -> source-a, mention from source-a.
    write_node(vault, "source-b", "source", source_kind="market-data", body="Cites `pillar-a`.")
    write_node(
        vault,
        "decision-a",
        "decision",
        edges=[edge("source-a")],
        body="Follows `pillar-a`; see also `source-a` and itself, `decision-a`.",
    )
    items = findings(vault)["unlinked-mention"]
    assert items == [
        "decision-a mentions `pillar-a` but has no edge to or from it",
        "source-b mentions `pillar-a` but has no edge to or from it",
    ]

    # An edge in either direction settles it.
    write_node(
        vault,
        "decision-a",
        "decision",
        edges=[edge("source-a"), edge("pillar-a", "supports")],
        body="Follows `pillar-a`.",
    )
    assert findings(vault)["unlinked-mention"] == [
        "source-b mentions `pillar-a` but has no edge to or from it"
    ]


def test_open_contradictions_listed_once(vault: Path) -> None:
    write_node(vault, "source-a", "source", source_kind="market-data")
    write_node(
        vault,
        "pillar-a",
        "pillar",
        edges=[edge("source-a"), edge("decision-a", "contradicts", note="pricing")],
    )
    write_node(
        vault,
        "decision-a",
        "decision",
        edges=[edge("source-a"), edge("pillar-a", "contradicts")],
    )
    assert findings(vault)["open-contradiction"] == [
        "decision-a contradicts pillar-a",
    ]


def test_review_due(vault: Path) -> None:
    write_node(vault, "source-old", "source", source_kind="market-data", verified_at="2024-01-01")
    write_node(vault, "pillar-old", "pillar", edges=[edge("source-old")], verified_at="2025-01-01")
    write_node(
        vault,
        "decision-older",
        "decision",
        edges=[edge("source-old")],
        verified_at="2024-06-01",
        staleness_signal="Revisit when pricing changes.",
    )
    write_node(
        vault,
        "decision-frozen",
        "decision",
        edges=[edge("source-old")],
        verified_at="2023-01-01",
        staleness_signal="Frozen — historical record.",
    )
    write_node(vault, "pillar-fresh", "pillar", edges=[edge("source-old")])
    items = findings(vault)["review-due"]
    assert [i.split(":")[0] for i in items] == ["decision-older", "pillar-old"]
    assert "staleness signal: Revisit when pricing changes." in items[0]

    assert [i.split(":")[0] for i in findings(vault, stale_after_months=24)["review-due"]] == [
        "decision-older"
    ]


def test_audit_cli_json(vault: Path) -> None:
    write_node(vault, "persona-lonely", "persona")
    result = runner.invoke(app, ["maintain", "audit", "--path", str(vault), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    lonely = [f for f in data["findings"] if f["code"] == "isolated-node"]
    assert lonely and lonely[0]["items"] == ["persona-lonely"]


def test_audit_cli_text_truncates_items(vault: Path) -> None:
    for i in range(4):
        write_node(vault, f"persona-{i}", "persona")
    result = runner.invoke(app, ["maintain", "audit", "--path", str(vault), "--max-items", "2"])
    assert result.exit_code == 0, result.output
    assert "persona-0" in result.output and "persona-1" in result.output
    assert "persona-3" not in result.output
    assert "…and 2 more" in result.output


def test_audit_cli_bad_today(vault: Path) -> None:
    result = runner.invoke(app, ["maintain", "audit", "--path", str(vault), "--today", "soon"])
    assert result.exit_code == 2


# ---------------------------------------------------------------------------
# Log file
# ---------------------------------------------------------------------------


def test_append_and_read_roundtrip(vault: Path) -> None:
    assert read_entries(vault) == []
    append_entry(vault, "ingest", "Q3 board deck", nodes=["source-a", "decision-b"],
                 note="Two decisions.\nOne open question.", today=TODAY)
    append_entry(vault, "query", "Why 7-day wear?", today=TODAY)

    text = log_path(vault).read_text()
    assert text.startswith("# Vault log")
    assert "## [2026-12-01] ingest | Q3 board deck" in text

    entries = read_entries(vault)
    assert [e.kind for e in entries] == ["ingest", "query"]
    assert entries[0].nodes == ["source-a", "decision-b"]
    assert entries[0].note == "Two decisions.\nOne open question."
    assert entries[1].nodes == [] and entries[1].note == ""


def test_append_never_rewrites_earlier_entries(vault: Path) -> None:
    append_entry(vault, "ingest", "first", today=TODAY)
    before = log_path(vault).read_text()
    append_entry(vault, "ingest", "second", today=TODAY)
    assert log_path(vault).read_text().startswith(before)


def test_read_limit_and_kind(vault: Path) -> None:
    for i in range(5):
        append_entry(vault, "ingest" if i % 2 == 0 else "query", f"entry {i}", today=TODAY)
    assert [e.title for e in read_entries(vault, limit=2)] == ["entry 3", "entry 4"]
    assert [e.title for e in read_entries(vault, kind="query")] == ["entry 1", "entry 3"]
    assert read_entries(vault, limit=0) == []


@pytest.mark.parametrize(("kind", "title"), [("Bad Kind", "t"), ("", "t"), ("ingest", "   ")])
def test_bad_entries_rejected(vault: Path, kind: str, title: str) -> None:
    with pytest.raises(LogError):
        append_entry(vault, kind, title)


def test_title_collapsed_and_heading_like_note_escaped(vault: Path) -> None:
    append_entry(
        vault, "note", "two\nlines", note="## [2026-01-01] ingest | fake heading", today=TODAY
    )
    append_entry(vault, "note", "after", today=TODAY)
    entries = read_entries(vault)
    assert [e.title for e in entries] == ["two lines", "after"]
    assert "fake heading" in entries[0].note


def test_log_does_not_trigger_index_rebuild(vault: Path) -> None:
    write_node(vault, "persona-a", "persona", body="zebracorn")
    search(vault, "zebracorn")
    append_entry(vault, "query", "anything", today=TODAY)
    assert search(vault, "zebracorn")["index"]["rebuilt"] is False


# ---------------------------------------------------------------------------
# .gitattributes: union merge for the log
# ---------------------------------------------------------------------------


def test_scaffold_writes_union_merge_rule(vault: Path) -> None:
    assert LOG_MERGE_RULE in (vault / ".gitattributes").read_text().splitlines()


def test_scaffold_appends_rule_to_existing_gitattributes(tmp_path: Path) -> None:
    target = tmp_path / "v"
    target.mkdir()
    (target / ".gitattributes").write_text("*.png binary")
    scaffold(target, "default", today=TODAY, init_git=False)
    lines = (target / ".gitattributes").read_text().splitlines()
    assert lines[0] == "*.png binary"
    assert lines.count(LOG_MERGE_RULE) == 1

    rerun = scaffold(target, "default", today=TODAY, init_git=False, force=True)
    assert (target / ".gitattributes") in rerun.files_skipped
    assert (target / ".gitattributes").read_text().splitlines().count(LOG_MERGE_RULE) == 1


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_log_entries_from_two_branches_merge_cleanly(vault: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(vault), "-c", "user.name=t", "-c", "user.email=t@example.com",
             "-c", "commit.gpgsign=false", *args],
            check=True, capture_output=True, text=True,
        ).stdout

    git("init", "-q", "-b", "main")
    append_entry(vault, "ingest", "base", today=TODAY)
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("switch", "-q", "-c", "other")
    append_entry(vault, "ingest", "from other branch", today=TODAY)
    git("commit", "-q", "-am", "other")
    git("switch", "-q", "main")
    append_entry(vault, "query", "from main", today=TODAY)
    git("commit", "-q", "-am", "main")

    git("merge", "-q", "--no-edit", "other")  # raises CalledProcessError on conflict
    titles = {e.title for e in read_entries(vault)}
    assert titles == {"base", "from other branch", "from main"}
    assert "<<<<<<<" not in log_path(vault).read_text()


# ---------------------------------------------------------------------------
# Automatic entries from repair and decay
# ---------------------------------------------------------------------------


def test_repair_logs_only_real_changes(vault: Path) -> None:
    path = write_node(vault, "persona-a", "persona")
    path.rename(path.with_name("persona-misnamed.md"))

    repair(vault, dry_run=True)
    assert read_entries(vault) == []

    repair(vault)
    entries = read_entries(vault)
    assert len(entries) == 1
    assert entries[0].kind == "repair"
    assert entries[0].nodes == ["persona-a"]
    assert "renamed-to-match-id" in entries[0].note

    repair(vault)  # idempotent: nothing to fix, nothing logged
    assert len(read_entries(vault)) == 1


def test_decay_logs_updates(vault: Path) -> None:
    write_node(vault, "metric-m", "metric", volatility_class="high")
    write_node(vault, "fact-f", "fact", metric_id="metric-m", verified_at="2026-10-01")

    decay(vault, today=TODAY, dry_run=True)
    assert read_entries(vault) == []

    decay(vault, today=TODAY)
    entries = read_entries(vault)
    assert [e.kind for e in entries] == ["decay"]
    assert entries[0].date == "2026-12-01"
    assert entries[0].nodes == ["fact-f"]

    decay(vault, today=TODAY)  # already decayed to this value
    assert len(read_entries(vault)) == 1


# ---------------------------------------------------------------------------
# CLI and MCP
# ---------------------------------------------------------------------------


def test_cli_log_add_and_show(vault: Path) -> None:
    added = runner.invoke(
        app,
        ["log", "add", "--path", str(vault), "-k", "lint", "-t", "Monthly lint",
         "-N", "pillar-a", "--date", "2026-11-30"],
    )
    assert added.exit_code == 0, added.output
    shown = runner.invoke(app, ["log", "show", "--path", str(vault), "--json"])
    data = json.loads(shown.output)
    assert data["entries"] == [
        {"date": "2026-11-30", "kind": "lint", "title": "Monthly lint",
         "nodes": ["pillar-a"], "note": ""}
    ]
    text = runner.invoke(app, ["log", "show", "--path", str(vault)])
    assert "[2026-11-30] lint | Monthly lint" in text.output


@pytest.mark.parametrize(
    "args",
    [["-k", "Bad Kind", "-t", "x"], ["-k", "lint", "-t", "x", "--date", "tomorrow"]],
)
def test_cli_log_add_errors(vault: Path, args: list[str]) -> None:
    assert runner.invoke(app, ["log", "add", "--path", str(vault), *args]).exit_code == 2


def test_cli_log_add_rejects_non_vault(tmp_path: Path) -> None:
    result = runner.invoke(app, ["log", "add", "--path", str(tmp_path), "-k", "lint", "-t", "x"])
    assert result.exit_code == 2
    assert not (tmp_path / "_system").exists()


def test_mcp_recent_log(vault: Path) -> None:
    append_entry(vault, "ingest", "one", today=TODAY)
    append_entry(vault, "query", "two", today=TODAY)
    response = Server(vault).handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "recent_log", "arguments": {"kind": "query"}}}
    )
    payload = json.loads(response["result"]["content"][0]["text"])
    assert [e["title"] for e in payload["entries"]] == ["two"]
