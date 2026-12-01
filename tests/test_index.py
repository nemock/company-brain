"""Tests for the derived search and graph index (`cb index` / `search` / `neighbors`)."""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from company_brain import index as index_mod
from company_brain.cli import app
from company_brain.index import (
    EmptyQueryError,
    UnknownNodeError,
    build_index,
    build_match_expression,
    index_path,
    neighbors,
    open_index,
    search,
)
from company_brain.query_helpers import get_node, list_nodes
from company_brain.scaffold import scaffold
from company_brain.vault import VaultNotFoundError

REPO_ROOT = Path(__file__).parent.parent
MEDDEV_VAULT = REPO_ROOT / "examples" / "meddev-fictional"

runner = CliRunner()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """A private copy of the meddev example, so index files never land in examples/."""

    dest = tmp_path / "meddev"
    shutil.copytree(MEDDEV_VAULT, dest)
    stale = index_path(dest)
    if stale.exists():
        stale.unlink()
    # The example has no notes; git doesn't keep the empty folder, so a fresh
    # checkout lacks it. Tests that add a note need it to exist.
    (dest / "notes").mkdir(exist_ok=True)
    return dest


def _ids(result: dict) -> list[str]:
    return [r["id"] for r in result["results"]]


# ---------------------------------------------------------------------------
# Building
# ---------------------------------------------------------------------------


def test_build_index_matches_vault_contents(vault: Path) -> None:
    stats = build_index(vault)
    nodes = list_nodes(vault)
    assert stats.node_count == len(nodes)
    assert stats.edge_count == sum(len(n["edges"]) for n in nodes)
    assert stats.rebuilt is True
    assert stats.in_memory is False
    assert index_path(vault).is_file()


def test_unchanged_vault_reuses_index(vault: Path) -> None:
    build_index(vault)
    conn, stats = open_index(vault)
    conn.close()
    assert stats.rebuilt is False


def test_no_temp_files_left_behind(vault: Path) -> None:
    build_index(vault)
    leftovers = [p.name for p in (vault / "_system").iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_corrupt_index_is_rebuilt(vault: Path) -> None:
    index_path(vault).write_bytes(b"not a sqlite file")
    result = search(vault, "pediatric")
    assert result["index"]["rebuilt"] is True
    assert result["count"] > 0


def test_unwritable_system_dir_falls_back_to_memory(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args, **kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(index_mod, "_rebuild_to_file", refuse)
    result = search(vault, "pediatric")
    assert result["index"]["in_memory"] is True
    assert "pillar-no-pediatric-use" in _ids(result)
    assert not index_path(vault).exists()


def test_non_vault_path_raises(tmp_path: Path) -> None:
    with pytest.raises(VaultNotFoundError):
        build_index(tmp_path)
    with pytest.raises(VaultNotFoundError):
        build_index(tmp_path / "missing")


def test_duplicate_ids_do_not_crash(vault: Path) -> None:
    original = vault / "pillars" / "pillar-no-pediatric-use.md"
    shutil.copy(original, vault / "notes" / "duplicate-of-pillar.md")
    stats = build_index(vault)
    assert stats.node_count == len({n["id"] for n in list_nodes(vault)})


# ---------------------------------------------------------------------------
# Query parsing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("pediatric", '"pediatric"'),
        ("510(k) predicate", '"510 k" OR "predicate"'),
        ("why 7-day wear", '"7 day" OR "wear"'),
        ("Pricing PRICING pricing", '"pricing"'),
    ],
)
def test_build_match_expression(query: str, expected: str) -> None:
    assert build_match_expression(query) == expected


def test_build_match_expression_all_terms() -> None:
    assert build_match_expression("pad adhesion", all_terms=True) == '"pad" AND "adhesion"'


@pytest.mark.parametrize("query", ["", "   ", "the and of", "?!"])
def test_queries_without_terms_raise(query: str) -> None:
    with pytest.raises(EmptyQueryError):
        build_match_expression(query)


@pytest.mark.parametrize(
    "query",
    ['510(k)', 'say "hello', "NEAR(x y)", "-foo *bar", "a AND (b OR", "title:pad", "^start"],
)
def test_fts_syntax_in_queries_is_neutralized(vault: Path, query: str) -> None:
    # None of these may surface as an sqlite3.OperationalError.
    search(vault, query)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def test_search_ranks_most_relevant_first(vault: Path) -> None:
    result = search(vault, "pad adhesion failure", limit=5)
    assert result["count"] == 5
    assert set(_ids(result)[:2]) == {
        "risk-insight-pad-adhesion-failure-affects-data-quality",
        "pattern-pad-adhesion-failure-precedes-data-dropout",
    }
    scores = [r["score"] for r in result["results"]]
    assert scores == sorted(scores, reverse=True)


def test_search_result_shape(vault: Path) -> None:
    hit = search(vault, "pediatric", limit=1)["results"][0]
    assert set(hit) == {
        "id", "title", "type", "namespace", "summary", "path",
        "confidence", "verified_at", "valid_from", "valid_until", "current",
        "score", "snippet",
    }
    assert hit["current"] is True
    assert (vault / hit["path"]).is_file()
    assert "[" in hit["snippet"]


def test_search_finds_body_only_terms(vault: Path) -> None:
    # "Stripe" appears in a fact node; search must reach bodies, not just titles.
    assert "fact-stripe-fee-2-9-percent-plus-30c" in _ids(search(vault, "stripe"))


def test_search_stems_words(vault: Path) -> None:
    assert "hypothesis-7-day-wear-improves-compliance" in _ids(search(vault, "improving"))


def test_search_filters(vault: Path) -> None:
    by_type = search(vault, "pediatric", type_name="question")
    assert by_type["results"]
    assert all(r["type"] == "question" for r in by_type["results"])

    by_ns = search(vault, "pad", namespace="risk-planning")
    assert by_ns["results"]
    assert all(r["namespace"] == "risk-planning" for r in by_ns["results"])

    assert search(vault, "pad", limit=2)["count"] == 2


def test_all_terms_narrows_results(vault: Path) -> None:
    loose = search(vault, "pediatric stripe", limit=50)
    strict = search(vault, "pediatric stripe", limit=50, all_terms=True)
    assert strict["count"] < loose["count"]


def test_search_with_no_hits(vault: Path) -> None:
    result = search(vault, "zebracorn")
    assert result["count"] == 0
    assert result["results"] == []


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------


def test_edited_node_is_reindexed(vault: Path) -> None:
    build_index(vault)
    node = vault / "pillars" / "pillar-no-pediatric-use.md"
    node.write_text(node.read_text().replace("\n# ", "\n# zebracorn ", 1))
    result = search(vault, "zebracorn")
    assert result["index"]["rebuilt"] is True
    assert _ids(result) == ["pillar-no-pediatric-use"]


def test_deleted_node_disappears(vault: Path) -> None:
    assert "fact-stripe-fee-2-9-percent-plus-30c" in _ids(search(vault, "stripe"))
    (vault / "facts" / "fact-stripe-fee-2-9-percent-plus-30c.md").unlink()
    assert "fact-stripe-fee-2-9-percent-plus-30c" not in _ids(search(vault, "stripe"))


def test_new_node_appears(vault: Path) -> None:
    build_index(vault)
    (vault / "notes" / "note-zebracorn.md").write_text(
        "---\nid: note-zebracorn\ntitle: Zebracorn sighting\ntype: note\n"
        "namespace: misc\nsummary: A note.\nedges: []\n---\n\nBody.\n"
    )
    assert _ids(search(vault, "zebracorn")) == ["note-zebracorn"]


# ---------------------------------------------------------------------------
# Neighbors
# ---------------------------------------------------------------------------


def test_neighbors_depth_one_matches_get_node(vault: Path) -> None:
    node_id = "decision-003-7-day-wear-not-14-day"
    walked = {n["id"] for n in neighbors(vault, node_id)["nodes"]}
    full = get_node(vault, node_id)
    direct = {e["target"] for e in full["edges_outbound"]} | {
        e["source"] for e in full["edges_inbound"]
    }
    direct.discard(node_id)
    assert walked == direct


def test_neighbors_deeper_walk_is_superset(vault: Path) -> None:
    node_id = "decision-003-7-day-wear-not-14-day"
    one = neighbors(vault, node_id, depth=1)
    two = neighbors(vault, node_id, depth=2)
    assert {n["id"] for n in one["nodes"]} < {n["id"] for n in two["nodes"]}
    assert {n["distance"] for n in two["nodes"]} == {1, 2}
    assert node_id not in {n["id"] for n in two["nodes"]}


def test_neighbors_direction_and_edge_type(vault: Path) -> None:
    source = "source-fda-510k-summary-K231234-cardiotrace"
    result = neighbors(vault, source, direction="in", edge_types=["derived_from"])
    assert result["nodes"]
    for node in result["nodes"]:
        assert node["via"] == {**node["via"], "direction": "in", "type": "derived_from"}
    assert neighbors(vault, source, direction="out")["count"] == 0


def test_neighbors_reports_dangling_edges(vault: Path) -> None:
    (vault / "notes" / "note-broken.md").write_text(
        "---\nid: note-broken\ntitle: Broken\ntype: note\nnamespace: misc\n"
        "summary: x\nedges:\n  - target: does-not-exist\n    type: related_to\n"
        "    weight: 0.5\n---\n"
    )
    result = neighbors(vault, "note-broken")
    assert result["count"] == 0
    assert result["dangling_edges"] == [
        {"from": "note-broken", "to": "does-not-exist", "type": "related_to", "direction": "out"}
    ]


def test_neighbors_rejects_bad_arguments(vault: Path) -> None:
    with pytest.raises(UnknownNodeError):
        neighbors(vault, "nope")
    with pytest.raises(ValueError):
        neighbors(vault, "pillar-no-pediatric-use", depth=0)
    with pytest.raises(ValueError):
        neighbors(vault, "pillar-no-pediatric-use", depth=4)
    with pytest.raises(ValueError):
        neighbors(vault, "pillar-no-pediatric-use", direction="sideways")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_search(vault: Path) -> None:
    result = runner.invoke(app, ["search", "pediatric", "--path", str(vault), "-t", "pillar"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["results"]
    assert all(r["type"] == "pillar" for r in data["results"])


def test_cli_search_errors_exit_2(vault: Path, tmp_path: Path) -> None:
    empty = runner.invoke(app, ["search", "the of", "--path", str(vault)])
    assert empty.exit_code == 2
    not_vault = runner.invoke(app, ["search", "pad", "--path", str(tmp_path / "nowhere")])
    assert not_vault.exit_code == 2


def test_cli_neighbors(vault: Path) -> None:
    result = runner.invoke(
        app,
        [
            "neighbors", "source-fda-510k-summary-K231234-cardiotrace",
            "--path", str(vault), "--direction", "in", "-e", "derived_from", "-d", "2",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["edge_types"] == ["derived_from"]
    assert data["count"] > 0

    bad = runner.invoke(app, ["neighbors", "nope", "--path", str(vault)])
    assert bad.exit_code == 2


def test_cli_index(vault: Path) -> None:
    result = runner.invoke(app, ["index", "--path", str(vault)])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["rebuilt"] is True
    assert data["node_count"] > 40


# ---------------------------------------------------------------------------
# Scaffold integration
# ---------------------------------------------------------------------------


def test_scaffolded_vault_gitignores_index(tmp_path: Path) -> None:
    result = scaffold(tmp_path / "v", "default", today=date(2026, 12, 1), init_git=False)
    gitignore = (result.vault_path / ".gitignore").read_text()
    assert "_system/cb-index.sqlite*" in gitignore


def test_search_on_fresh_empty_vault(tmp_path: Path) -> None:
    result = scaffold(tmp_path / "v", "default", today=date(2026, 12, 1), init_git=False)
    assert search(result.vault_path, "anything")["count"] == 0
