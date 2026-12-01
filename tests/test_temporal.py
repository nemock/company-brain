"""Tests for validity windows and supersession (valid_from / valid_until,
supersedes / superseded_by) across the validator, repair, audit, retrieval,
MCP and renders."""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from company_brain.cli import app
from company_brain.index import neighbors, search
from company_brain.maintain import audit, repair
from company_brain.mcp_server import INVALID_PARAMS, Server
from company_brain.query_helpers import get_node, list_nodes
from company_brain.render import list_scaffold_names, render_mrd, render_one_pager, render_scaffold
from company_brain.scaffold import scaffold
from company_brain.temporal import current_view, status, supersessions
from company_brain.validator import validate
from company_brain.vault import load_vault
from company_brain.vault_log import read_entries

TODAY = date(2026, 12, 1)
REPO_ROOT = Path(__file__).parent.parent
MEDDEV_VAULT = REPO_ROOT / "examples" / "meddev-fictional"
runner = CliRunner()

_FOLDERS = {
    "pillar": "pillars",
    "decision": "decisions",
    "source": "sources",
    "fact": "facts",
    "persona": "entities/personas",
}


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return scaffold(tmp_path / "v", "default", today=TODAY, init_git=False).vault_path


def write_node(vault: Path, node_id: str, node_type: str, *, edges=None, body="", **extra) -> Path:
    fm = {
        "id": node_id,
        "title": f"Title of {node_id}",
        "type": node_type,
        "namespace": "test",
        "summary": f"Summary of {node_id}.",
        "auto_inject": False,
        "confidence": 0.8,
        "verified_at": "2026-11-20",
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


def edge(target: str, edge_type: str) -> dict:
    return {"target": target, "type": edge_type, "weight": 0.9}


def frontmatter(path: Path) -> dict:
    text = path.read_text()
    return yaml.safe_load(text.split("---\n")[1])


@pytest.fixture
def pricing(vault: Path) -> Path:
    """Old pricing fact superseded by a new one that took effect 2026-07-01,
    plus a current decision that still derives from the old fact."""

    write_node(vault, "source-a", "source", source_kind="market-data")
    write_node(
        vault, "fact-price-2025", "fact", body="Seat price is 40 dollars.",
        edges=[edge("source-a", "derived_from")], valid_from="2025-01-01",
    )
    write_node(
        vault, "fact-price-2026", "fact", body="Seat price is 55 dollars.",
        edges=[edge("source-a", "derived_from"), edge("fact-price-2025", "supersedes")],
        valid_from="2026-07-01",
    )
    write_node(
        vault, "decision-discount", "decision", body="Discount anchored to the seat price.",
        edges=[edge("fact-price-2025", "derived_from")],
    )
    return vault


# ---------------------------------------------------------------------------
# The validity rule
# ---------------------------------------------------------------------------


def _status(vault: Path, node_id: str, day: date):
    v = load_vault(vault)
    return status(v.nodes_by_id[node_id], day, supersessions(v))


def test_node_without_temporal_fields_is_current(vault: Path) -> None:
    write_node(vault, "persona-a", "persona")
    s = _status(vault, "persona-a", TODAY)
    assert s.valid and s.reason is None


def test_valid_from_and_until(vault: Path) -> None:
    write_node(vault, "fact-future", "fact", valid_from="2027-01-01")
    write_node(vault, "fact-ended", "fact", valid_until="2026-12-01")  # exclusive
    write_node(vault, "fact-open", "fact", valid_until="2026-12-02")
    assert _status(vault, "fact-future", TODAY).reason == "not-yet-valid"
    assert _status(vault, "fact-ended", TODAY).reason == "ended"
    assert _status(vault, "fact-ended", date(2026, 11, 30)).valid
    assert _status(vault, "fact-open", TODAY).valid


def test_supersession_takes_effect_at_successor_valid_from(pricing: Path) -> None:
    assert _status(pricing, "fact-price-2025", date(2026, 6, 30)).valid
    old = _status(pricing, "fact-price-2025", TODAY)
    assert old.reason == "superseded" and old.superseded_by == ["fact-price-2026"]
    assert _status(pricing, "fact-price-2026", date(2026, 6, 30)).reason == "not-yet-valid"


def test_supersession_without_date_is_immediate(vault: Path) -> None:
    write_node(vault, "fact-old", "fact")
    write_node(vault, "fact-new", "fact", edges=[edge("fact-old", "supersedes")])
    assert _status(vault, "fact-old", date(2000, 1, 1)).reason == "superseded"


def test_superseded_by_alone_counts(vault: Path) -> None:
    write_node(vault, "fact-new", "fact")
    write_node(vault, "fact-old", "fact", edges=[edge("fact-new", "superseded_by")])
    assert _status(vault, "fact-old", TODAY).reason == "superseded"


def test_current_view_drops_history(pricing: Path) -> None:
    ids = {n.id for n in current_view(load_vault(pricing), TODAY).nodes}
    assert "fact-price-2025" not in ids
    assert {"fact-price-2026", "decision-discount", "source-a"} <= ids


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


def _codes(vault: Path) -> dict[str, str]:
    return {i.code: i.severity for i in validate(vault)}


def test_valid_temporal_fields_validate_clean(pricing: Path) -> None:
    codes = _codes(pricing)
    assert not {"invalid-date", "validity-window-inverted", "self-supersession"} & set(codes)
    assert "supersedes-type-mismatch" not in codes


@pytest.mark.parametrize(
    ("extra", "code"),
    [
        ({"valid_from": "July 2026"}, "invalid-date"),
        ({"valid_until": "2026-13-01"}, "invalid-date"),
        ({"valid_from": "2026-06-01", "valid_until": "2026-06-01"}, "validity-window-inverted"),
        ({"valid_from": "2026-06-01", "valid_until": "2026-01-01"}, "validity-window-inverted"),
    ],
)
def test_bad_validity_windows(vault: Path, extra: dict, code: str) -> None:
    write_node(vault, "fact-x", "fact", **extra)
    assert _codes(vault)[code] == "error"


def test_self_supersession_is_an_error(vault: Path) -> None:
    write_node(vault, "fact-x", "fact", edges=[edge("fact-x", "supersedes")])
    assert _codes(vault)["self-supersession"] == "error"


def test_cross_type_supersession_is_a_warning(vault: Path) -> None:
    write_node(vault, "fact-x", "fact")
    write_node(vault, "decision-x", "decision", edges=[edge("fact-x", "supersedes")])
    assert _codes(vault)["supersedes-type-mismatch"] == "warning"


# ---------------------------------------------------------------------------
# Repair
# ---------------------------------------------------------------------------


def test_repair_adds_inverse_and_closes_window(pricing: Path) -> None:
    old_path = pricing / "facts" / "fact-price-2025.md"

    preview = repair(pricing, dry_run=True)
    assert {a.code for a in preview.actions} == {"added-inverse-edge", "closed-superseded-validity"}
    assert "valid_until" not in frontmatter(old_path)

    repair(pricing)
    fm = frontmatter(old_path)
    assert fm["valid_until"] == date(2026, 7, 1)
    assert {"target": "fact-price-2026", "type": "superseded_by"}.items() <= fm["edges"][-1].items()

    second = repair(pricing)
    assert second.actions == []
    assert [e.kind for e in read_entries(pricing)] == ["repair"]
    assert _codes(pricing).get("validity-window-inverted") is None


def test_repair_never_overwrites_explicit_valid_until(vault: Path) -> None:
    old = write_node(vault, "fact-old", "fact", valid_until="2026-03-01")
    write_node(
        vault, "fact-new", "fact", valid_from="2026-07-01", edges=[edge("fact-old", "supersedes")]
    )
    repair(vault)
    assert str(frontmatter(old)["valid_until"]) == "2026-03-01"


@pytest.mark.parametrize(
    "new_extra",
    [{}, {"valid_from": "2024-01-01"}],  # no date to copy; date would invert the window
)
def test_repair_leaves_ambiguous_cases(vault: Path, new_extra: dict) -> None:
    old = write_node(vault, "fact-old", "fact", valid_from="2025-01-01")
    write_node(vault, "fact-new", "fact", edges=[edge("fact-old", "supersedes")], **new_extra)
    actions = repair(vault).actions
    assert "closed-superseded-validity" not in {a.code for a in actions}
    assert "valid_until" not in frontmatter(old)


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


def _findings(vault: Path) -> dict[str, list[str]]:
    return {f.code: f.items for f in audit(vault, today=TODAY).findings}


def test_audit_flags_current_claims_resting_on_outdated_nodes(pricing: Path) -> None:
    assert _findings(pricing)["rests-on-outdated"] == [
        "decision-discount derived_from fact-price-2025 (superseded by fact-price-2026)"
    ]


def test_audit_ignores_history_resting_on_history(pricing: Path) -> None:
    # Retire the decision too: a superseded node leaning on a superseded
    # node is consistent history, not a problem.
    write_node(
        pricing, "decision-discount-v2", "decision",
        edges=[edge("fact-price-2026", "derived_from"), edge("decision-discount", "supersedes")],
    )
    assert "rests-on-outdated" not in _findings(pricing)


def test_audit_reports_ended_nodes(vault: Path) -> None:
    write_node(vault, "fact-old", "fact", valid_until="2026-01-01")
    write_node(vault, "decision-a", "decision", edges=[edge("fact-old", "derived_from")])
    assert _findings(vault)["rests-on-outdated"] == [
        "decision-a derived_from fact-old (ended 2026-01-01)"
    ]


def test_review_due_skips_history(vault: Path) -> None:
    write_node(vault, "fact-old", "fact", verified_at="2024-01-01")
    write_node(vault, "fact-new", "fact", edges=[edge("fact-old", "supersedes")])
    assert "review-due" not in _findings(vault)


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------


def test_search_flags_and_ranks_history_last(pricing: Path) -> None:
    results = search(pricing, "seat price", as_of=TODAY)["results"]
    flags = {r["id"]: r["current"] for r in results}
    assert flags["fact-price-2025"] is False and flags["fact-price-2026"] is True
    order = [r["id"] for r in results]
    assert order.index("fact-price-2026") < order.index("fact-price-2025")
    old = next(r for r in results if r["id"] == "fact-price-2025")
    assert old["valid_from"] == "2025-01-01"


def test_search_current_only_and_as_of(pricing: Path) -> None:
    now = {r["id"] for r in search(pricing, "seat price", current_only=True, as_of=TODAY)["results"]}
    assert "fact-price-2026" in now and "fact-price-2025" not in now

    then = search(pricing, "seat price", current_only=True, as_of=date(2026, 3, 1))
    assert then["as_of"] == "2026-03-01"
    ids = {r["id"] for r in then["results"]}
    assert "fact-price-2025" in ids and "fact-price-2026" not in ids


def test_search_ignores_unparseable_dates(vault: Path) -> None:
    write_node(vault, "fact-x", "fact", body="zebracorn", valid_from="someday")
    assert search(vault, "zebracorn")["results"][0]["valid_from"] is None


def test_neighbors_carry_current_flag(pricing: Path) -> None:
    result = neighbors(pricing, "fact-price-2026", direction="out", as_of=TODAY)
    flags = {n["id"]: n["current"] for n in result["nodes"]}
    assert flags == {"source-a": True, "fact-price-2025": False}
    assert result["start"]["current"] is True


def test_list_and_get_node(pricing: Path) -> None:
    listed = {n["id"]: n["current"] for n in list_nodes(pricing, type_name="fact", as_of=TODAY)}
    assert listed == {"fact-price-2025": False, "fact-price-2026": True}
    assert [n["id"] for n in list_nodes(pricing, type_name="fact", current_only=True, as_of=TODAY)] == [
        "fact-price-2026"
    ]
    temporal = get_node(pricing, "fact-price-2025")["temporal"]
    assert temporal["superseded_by"] == ["fact-price-2026"]
    assert temporal["valid_from"] == "2025-01-01"


def test_cli_temporal_flags(pricing: Path) -> None:
    result = runner.invoke(
        app,
        ["search", "seat price", "--path", str(pricing), "--current-only", "--as-of", "2026-03-01"],
    )
    assert result.exit_code == 0, result.output
    assert {r["id"] for r in json.loads(result.output)["results"]} >= {"fact-price-2025"}

    listed = runner.invoke(app, ["list-nodes", "--path", str(pricing), "-t", "fact", "--current-only"])
    assert listed.exit_code == 0, listed.output

    bad = runner.invoke(app, ["search", "price", "--path", str(pricing), "--as-of", "soon"])
    assert bad.exit_code == 2


def test_mcp_temporal_arguments(pricing: Path) -> None:
    server = Server(pricing)

    def call(args: dict) -> dict:
        return server.handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "search", "arguments": args}}
        )

    ok = call({"query": "seat price", "current_only": True, "as_of": "2026-03-01"})
    ids = {r["id"] for r in json.loads(ok["result"]["content"][0]["text"])["results"]}
    assert "fact-price-2025" in ids and "fact-price-2026" not in ids
    assert call({"query": "price", "as_of": "March"})["error"]["code"] == INVALID_PARAMS


# ---------------------------------------------------------------------------
# Renders: documents describe what holds on their own date
# ---------------------------------------------------------------------------


OLD_PILLAR_TITLE = "Non-Goal: We Do Not Pursue Pediatric Use"
NEW_PILLAR_TITLE = "Pediatric Use Is In Scope From 2026-07"


@pytest.fixture
def meddev_with_reversal(tmp_path: Path) -> Path:
    """The meddev example, with its no-pediatric non-goal pillar superseded
    on 2026-07-01. Other nodes still point at the old pillar."""

    dest = tmp_path / "meddev"
    shutil.copytree(MEDDEV_VAULT, dest)
    old = yaml.safe_load(
        (dest / "pillars" / "pillar-no-pediatric-use.md").read_text().split("---\n")[1]
    )
    new = {
        **old,
        "id": "pillar-pediatric-in-scope",
        "title": NEW_PILLAR_TITLE,
        "summary": "Pediatric ambulatory monitoring is now in scope.",
        "valid_from": "2026-07-01",
        "primary": False,
        "edges": old["edges"] + [edge("pillar-no-pediatric-use", "supersedes")],
    }
    (dest / "pillars" / "pillar-pediatric-in-scope.md").write_text(
        f"---\n{yaml.safe_dump(new, sort_keys=False)}---\n\n# {NEW_PILLAR_TITLE}\n"
    )
    return dest


def test_mrd_uses_the_pillar_current_on_its_date(meddev_with_reversal: Path) -> None:
    after = render_mrd(meddev_with_reversal, generation_date=TODAY, write=False).content
    assert NEW_PILLAR_TITLE in after and OLD_PILLAR_TITLE not in after

    before = render_mrd(meddev_with_reversal, generation_date=date(2026, 5, 27), write=False).content
    assert OLD_PILLAR_TITLE in before and NEW_PILLAR_TITLE not in before


def test_gaps_for_doc_ignores_superseded_nodes(tmp_path: Path) -> None:
    # Gap reports must count what a render would use: once a pillar is
    # superseded, the report cites its successor, never the old one.
    v = scaffold(tmp_path / "v", "default", today=TODAY, init_git=False).vault_path
    write_node(v, "source-a", "source", source_kind="market-data")
    write_node(v, "pillar-old", "pillar", edges=[edge("source-a", "derived_from")])
    before = runner.invoke(app, ["gaps-for-doc", "mrd", "--path", str(v)])
    write_node(
        v, "pillar-new", "pillar",
        edges=[edge("source-a", "derived_from"), edge("pillar-old", "supersedes")],
    )
    after = runner.invoke(app, ["gaps-for-doc", "mrd", "--path", str(v)])
    assert before.exit_code == after.exit_code == 0, after.output
    assert '"pillar-old"' in before.output
    assert '"pillar-old"' not in after.output
    assert '"pillar-new"' in after.output


def test_every_document_renders_with_superseded_nodes(meddev_with_reversal: Path) -> None:
    one_pager = render_one_pager(meddev_with_reversal, generation_date=TODAY, write=False).content
    assert OLD_PILLAR_TITLE not in one_pager
    for name in list_scaffold_names():
        result = render_scaffold(name, meddev_with_reversal, generation_date=TODAY, write=False)
        assert OLD_PILLAR_TITLE not in result.content, name
