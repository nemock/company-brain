# Changelog

All notable changes to company-brain. Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The schema is data; profile / node-type / edge-type additions are minor-version-breaking only if they require existing vaults to change. Additions that older vaults can ignore are non-breaking.

## [1.0.0] — 2026-12-01

The 1.0 release. A review of how current company-brain and LLM-wiki systems are built found four gaps, and this release closes them. Search: until now the `query` skill found candidates only by reading node summaries, which stops working at a few hundred nodes and can't find a node by what its body says. Reach: only a Claude Code session sitting in the vault folder could query it. Upkeep: the audit couldn't see orphaned nodes, unsourced claims or broken links, and nothing recorded what changed when. Time: a changed fact could only be overwritten, losing what the company believed before. The markdown files remain the source of truth throughout; every new index is derived and disposable, and no existing node has to change.

Semver from here: a vault that validates on 1.0 keeps validating on every 1.x release.

### Added

- **`src/company_brain/index.py`** — builds `<vault>/_system/cb-index.sqlite` from the node files: a `nodes` table, an `edges` table indexed in both directions, and an FTS5 table over title, summary, tags, `applicable_when` and body (porter stemming, BM25 with title and summary weighted above body). Every read fingerprints the node files (path, mtime, size; stat only) and rebuilds when anything changed, so the index is never stale. Rebuilds write to a temp file and rename atomically. A read-only vault falls back to an in-memory index for that call. No new dependencies (SQLite FTS5 ships with python.org, Homebrew and uv-managed Pythons); a Python without FTS5 gets a clear error.
- **`cb search "<query>"`** — ranked search with `--type`, `--namespace`, `--limit`, `--all-terms` and `--rebuild`. Natural-language input is made safe: every term is quoted, punctuated words such as `510(k)` or `7-day` become exact phrases, and a short stopword list is dropped. JSON output includes a `score` (higher is better) and a match `snippet`.
- **`cb neighbors <id>`** — breadth-first walk over typed edges, `--depth` 1–3, `--direction out|in|both`, repeatable `--edge-type`. Each reached node is reported once at its shortest distance with the edge that reached it; edges to missing ids are listed under `dangling_edges`.
- **`cb index`** — force a rebuild and print stats. Rarely needed.
- **`cb mcp serve --path <vault>`** ([`src/company_brain/mcp_server.py`](src/company_brain/mcp_server.py)) — a read-only MCP server over stdio, so Claude Desktop, Claude Code, Cursor and other MCP clients can query a vault without a shell. Tools: `search`, `get_node`, `neighbors`, `list_nodes`, `describe_profile`, `recent_log`, all annotated read-only. The `initialize` response carries the retrieval protocol as server instructions (pillars first, search, walk edges, cite node ids, flag low confidence and staleness). The vault is fixed at startup and no tool accepts a path. Implemented on the standard library (newline-delimited JSON-RPC 2.0; `initialize`, `ping`, `tools/list`, `tools/call`; protocol revisions 2024-11-05 through 2025-11-25), so no new dependency. Bad arguments are JSON-RPC errors; a tool that runs but can't answer (unknown id, stopword-only query) returns `isError: true` so the model can correct itself. Verified end to end with a headless Claude Code session. Pulled forward from the v2 roadmap.
- **`vault.iter_node_files`** — the node-file walker, now public so the index can fingerprint without parsing.
- **Lint checks in `cb maintain audit`** ([`src/company_brain/maintain.py`](src/company_brain/maintain.py)) — seven new findings, each listing the nodes involved: `isolated-node`, `unused-source`, `no-provenance` (pillar/decision/pattern/hypothesis/fact without `derived_from`), `dangling-mention` and `unlinked-mention` (markdown links to local `.md` files, resolved by target rather than label; `[[wikilinks]]`; backticked ids; fenced code ignored), `open-contradiction`, and `review-due` (`verified_at` older than `--stale-after-months`, default 6; sources and nodes whose `staleness_signal` starts "Frozen" are skipped). New flags: `--json`, `--today`, `--stale-after-months`, `--max-items`. `AuditFinding` gains an `items` list. Run against the bundled examples, the checks surface real gaps: `saas-fictional` bodies link to decisions and pillars that have no matching edge.
- **The vault log, `_system/LOG.md`** ([`src/company_brain/vault_log.py`](src/company_brain/vault_log.py)) — append-only, committed, one parseable heading per entry (`## [2026-12-01] ingest | Q3 board deck`) plus optional `Nodes:` line and note. `cb log add` / `cb log show` (`--kind`, `--limit`, `--json`). `cb maintain repair` and `decay` append an entry when they change a node (dry runs and no-op re-runs don't). The index fingerprint ignores the log, so logging never forces a search-index rebuild.
- **Vault `.gitattributes`** — `cb scaffold` writes `_system/LOG.md merge=union`, so log entries appended on two branches merge without a conflict (tested against real git). Additive: an existing `.gitattributes` gets the one rule appended and is otherwise untouched; existing vaults pick it up on their next `cb scaffold --force`.
- **Change over time** ([`src/company_brain/temporal.py`](src/company_brain/temporal.py), [docs/schema.md → Change over time](docs/schema.md#change-over-time)) — optional `valid_from` / `valid_until` base fields and a `supersedes` / `superseded_by` edge pair (declared inverses). A node is valid on date D when inside its window and not superseded with effect on or before D (the successor's `valid_from`, or at once). One rule, applied everywhere:
  - `cb search`, `cb list-nodes`, `cb neighbors` and `cb get-node` mark every node `current`; search ranks current nodes first. `--current-only` drops history and `--as-of YYYY-MM-DD` answers "what held then"; the MCP `search`, `list_nodes` and `neighbors` tools take `current_only` / `as_of`, and the server instructions tell the model to answer from current nodes and present older ones as history.
  - `cb render` builds every document from the nodes valid on its `generation_date`, so an MRD never presents a superseded fact as current and a pinned-date render reproduces what was true then.
  - `cb maintain repair` fills the inverse `superseded_by` edge and sets a superseded node's `valid_until` from its successor's `valid_from`; never overwrites an explicit value or inverts a window.
  - `cb maintain audit` adds `rests-on-outdated` (a current node whose `derived_from` / `depends_on` / `supports` / `part_of` edge points at a superseded, ended or not-yet-valid node); `review-due` skips history.
  - `cb validate` errors on unparseable dates (`invalid-date`), `valid_until <= valid_from` (`validity-window-inverted`) and `self-supersession`; warns on `supersedes-type-mismatch`.
- **`recent_log` MCP tool** — the newest log entries, so an agent arriving at a vault can see what changed recently.

### Changed

- **`query` skill** — Stage B now starts with `cb search` and falls back to `cb list-nodes` for type-shaped questions; Stage D documents `cb neighbors` for multi-hop walks. Checks `cb log show` before answering. New "Filing a good answer back" section: with the user's OK, a synthesized answer becomes a `note` node (`tags: [query-answer]`) with a `derived_from` edge to every node it cites, then a `query` log entry.
- **`maintain` skill** — documents the lint checks and adds a judgment-based lint pass for what code can't find (implicit contradictions, entities mentioned often with no node of their own). Proposes fixes, writes only on approval, logs the pass.
- **`intake` and `atomize` skills** — end each session with a `cb log add` entry listing the nodes created. When new information replaces a node, they write a new node with `valid_from` and a `supersedes` edge instead of editing the old one; atomize uses `contradicts` when neither claim is clearly newer.
- **Edge set** — 12 types (was 10).
- **`cb maintain audit`** — prints each finding's node list (capped by `--max-items`).
- **`cb gaps-for-doc`** — counts only nodes current today, matching what `cb render` will use; a section only a superseded node would fill is reported as a gap.
- **Scaffolded vault README** — documents search, `--as-of`, superseding, the MCP server, the lint checks and the log; drops the stale note that logo embedding was still to come; corrects the claim that `cb scaffold --force` overwrites hand edits (it hasn't since v0.6.0).
- **Version 1.0.0**; PyPI classifier `Development Status :: 4 - Beta` (was `2 - Pre-Alpha`); the pre-1.0 banner is gone from the README and `cb`.
- **Example vaults** — `_system/*.md`, `.gitignore`, `.gitattributes` and README refreshed from the 1.0 scaffold (original 2026-05-25 scaffold date kept); all 48 committed exports regenerated at 2026-12-01. Only the footer line changed in each export, which confirms the release leaves existing document content alone.
- **Vault `.gitignore` managed block** — ignores `_system/cb-index.sqlite*` and its temp files. Existing vaults pick this up on `cb scaffold --force`; until then, add the two lines by hand or leave the file untracked.

### Fixed

- **Package build.** `pyproject.toml` force-included `templates/` and `intake/manifests/`, which already ship inside the `src/company_brain` package. Current hatchling rejects the duplicate wheel entries, so `uv build` and the README's `uv tool install git+...` failed (v0.8.1 fails the same way today). The force-include table is gone; the wheel carries all 25 templates and manifests, confirmed by installing the built wheel into a clean venv and rendering an MRD and a scaffold from it.
- **CI lint.** The dev extra allowed any `ruff>=0.6`, and `uv.lock` isn't committed, so CI installed the newest ruff, whose wider default rules fail across the codebase (87 findings, none from this release's code). Pinned to `ruff==0.15.13`, the version the codebase is clean under. Adopting the newer rules is a separate cleanup.
- **Audit mention detection** reads a markdown link to a local `.md` file by its target, so a link labelled with a shorthand id (``[`decision-002`](../decisions/decision-002-x.md)``) no longer counts as a dangling mention.

### Documentation

- **[docs/user-guide.md](docs/user-guide.md)** (new) — running a vault after the first day: how a vault thinks, capture, questions, change over time, documents, upkeep, teams, troubleshooting, command reference.
- **[docs/vault-as-git-repository.md](docs/vault-as-git-repository.md)** (new) — promised by the PRD, the ROADMAP and every scaffolded `.gitignore` since v0.1.0, and missing until now. What's committed and why, team workflow, why the log union-merges, upgrading a shared vault.
- **README, adoption guide, schema doc, PRD, ROADMAP, skills** — updated for 1.0.

### Migration

- **Existing vaults: no node changes required.** Run `cb scaffold --force` once after upgrading to refresh `_system/*.md`, add the search index to the `.gitignore` managed block, add `.gitattributes`, and refresh the README auto-section. Review the diff and commit it as its own change.
- **The vault README's hand-written part isn't rewritten** by `--force`, so a vault scaffolded before 1.0 keeps its old command reference there. Compare with a fresh `cb scaffold` in a scratch folder if you want the new text.
- **MCP:** register each vault with `claude mcp add <name> -- cb mcp serve --path <abs-path>` or the JSON equivalent in other clients.

### Tests

559 passing (was 418 in v0.8.1; +141 new across [`tests/test_index.py`](tests/test_index.py), [`tests/test_mcp_server.py`](tests/test_mcp_server.py), [`tests/test_lint_and_log.py`](tests/test_lint_and_log.py) and [`tests/test_temporal.py`](tests/test_temporal.py), including a real-git union-merge test and a render of all 21 documents against a vault with a superseded pillar). Ruff clean.

---

## [0.8.1] — 2026-06-01

Branding logo embedding. The branding loader has detected `_branding/logo.png` since v0.3.0, but no template or writer actually consumed it — the README's "primary logo used in document headers" was aspirational. v0.8.1 closes that gap end-to-end: docx renders embed the logo as a centered image at the top of the document, HTML renders embed it as a base64 data URL inside the wrapper. Surfaced 2026-06-01 during dogfood on the [Panda Surgical](https://www.panda-surgical.com/) public-research vault.

### Added

- **`_add_logo_header` in `docx_writer.py`** — when `branding.logo_path` resolves, the docx render inserts a centered logo paragraph (1.5 inches wide) before the document title. Image bytes embed as `word/media/image1.png` via python-docx's standard image-relationship machinery. The existing `_normalize_docx_zip` pass picks up the new entries in its sort + epoch-stamp normalization, so byte-determinism survives.
- **`_logo_to_data_url` in `html_writer.py`** — encodes the logo as a `data:<mime>;base64,...` URL and threads it into the wrapper as `logo_data_url`. PNG, JPG, JPEG, and SVG suffixes are recognized. Self-contained HTML — the rendered file can be emailed without losing branding.
- **`html-wrapper.html.j2`** — new `<img class="brand-logo">` block guarded by `{% if logo_data_url %}`, centered with `max-width: 180px; max-height: 96px;` so logos of varying aspect ratios stay proportional. Backward-compatible: a vault without a logo file renders identically to v0.8.0.
- **7 new tests** in [`tests/test_render_formats.py`](tests/test_render_formats.py): docx-with-logo embeds the bytes in `word/media/`, docx-without-logo has no `media/` entries, docx-with-logo stays byte-identical on repeat (the v0.6.0 determinism contract holds with the new image), html-with-logo includes a base64 data URL, html-without-logo omits the `<img>` tag entirely, html-with-logo is idempotent, and the docx-with-logo paragraph structure adds exactly one leading paragraph for the logo without disturbing the rest of the document.

### Changed

- **Version stamp** in `pyproject.toml`, `src/company_brain/__init__.py`, and footer lines of every generated document: `0.8.0` → `0.8.1`.

### Migration

- **Existing vaults: no action required.** Drop a `logo.png` (or `.jpg`, `.jpeg`, `.svg`) into `<vault>/_branding/` to opt in. Without it, output is identical to v0.8.0 modulo the version stamp.
- **Adopters with a logo already in place** (the file's been valid input since v0.3.0): the next `cb render mrd --format docx` and `cb render <doc> --format html` will pick it up automatically.

### Tests

418 passing (was 411 in v0.8.0; +7 new). Ruff clean.

---

## [0.8.0] — 2026-05-27

Primary-entity marking. Closes the alphabetical-sort gap that surfaced during meta-vault dogfooding: when a vault has more than one persona, product, or competitor, the doc-generators previously picked one by id sort, which produced wrong representatives whenever entities were named semantically (`persona-founder`, `persona-lead-product-manager`, `persona-lead-marketing-manager`) instead of by priority prefix. v0.8.0 adds an optional `primary: bool` field on the base frontmatter; generators check it first and fall back to alphabetical with a footer note. Backward-compatible: pre-existing vaults render unchanged except for the new fallback note.

Source spec: [`docs/specs/spec-primary-entity-marking.md`](docs/specs/spec-primary-entity-marking.md).

### Added

- **`primary: bool` on base frontmatter** ([`src/company_brain/schema/frontmatter.py`](src/company_brain/schema/frontmatter.py)) — optional boolean, default `false`, scoped per `(type, namespace)` so a primary persona in `market` and a primary persona in `partners` can coexist. Documented in the regenerated `_system/FRONTMATTER-SCHEMA.md` for every scaffolded vault.
- **`cb validate --strict`** ([`src/company_brain/validator.py`](src/company_brain/validator.py)) — emits warnings for two primary-related conditions: multiple primaries in the same `(type, namespace)` pair (`multiple-primaries`), and rendered output in `exports/` for a primary-selecting generator with no primary of the relevant type marked in the vault (`exports-no-primary`). Both are warnings, never errors; the validate exit code is unaffected. Default `cb validate` stays silent on primary marking.
- **Primary-selection logic in five generators** — `one-pager`, `mrd`, `sales-battle-card`, `press-release`, `onboarding-doc`. Each filters by `primary: true` first; on multiple primaries, picks alphabetically-by-id; on no primary, falls back to the historical alphabetical (or, for the one-pager pillar slot, confidence-then-id) selection with a footer note. Pillar selection layers primary-first on top of the existing confidence heuristic rather than replacing it. The sales-battle-card `--competitor <id>` CLI flag still wins over `primary: true` (explicit choice trumps frontmatter).
- **Footer-note discipline** — every primary-selecting generator surfaces fallback selections under a `_Notes:_` block above the controlled-document footer. Strings: `"No primary <type> marked; selected <id> by id sort."` and `"Multiple <type> nodes marked primary; selected <id> alphabetically."` (or `"by confidence"` for the pillar slot). Discipline is unconditional — Decision 6 in the v0.8.0 plan — so an under-marked vault stays visible until the gap is addressed.
- **Intake skill: primary-marking behavior** ([`skills/intake/SKILL.md`](skills/intake/SKILL.md)) — first-of-type entity captured in a session auto-marks `primary: true` when the vault has no prior entity of that type. Subsequent entities default to `primary: false`. Recognizes `--make-primary <id>` (or natural-language equivalents) as a user request to demote the current primary and promote the named node. Profile-conditional types (risk, IFU, clearance, hazard, etc.) are excluded — they have no "representative" semantics.
- **27 new tests** spanning schema, validator, and the five generators. The new [`tests/test_primary_selection.py`](tests/test_primary_selection.py) consolidates per-generator behavior into one discoverable suite (17 tests); validator `--strict` adds 8 tests in [`tests/test_validator.py`](tests/test_validator.py); schema and FRONTMATTER-SCHEMA.md additions add 2 in [`tests/test_schema.py`](tests/test_schema.py) and [`tests/test_scaffold.py`](tests/test_scaffold.py).

### Changed

- **`examples/meddev-fictional/` and `examples/saas-fictional/`** — intended primaries marked (`product-vitalisens-cardio`, `persona-ambulatory-cardiac-patient`, `competitor-cardiotrace-inc`, `pillar-icp-ambulatory-cardiac-patients` for the meddev vault; the lone `product-loftwing-insights`, `persona-vpe-scaling-saas`, `competitor-flightpath-eng`, `pillar-icp-vpe-scaling-saas` for the saas vault). All committed exports regenerated against v0.8.0 with the pinned generation date `2026-05-27`; renders are footer-note-free under `cb validate --strict`.
- **Version stamp** in `pyproject.toml`, `src/company_brain/__init__.py`, and footer lines of every generated document: `0.7.0` → `0.8.0`.

### Migration

- **Existing vaults: no action required.** `primary` is optional; vaults without it render unchanged except for the new footer note when a generator falls back to alphabetical. Mark intended primaries to silence the note.
- **Adopters who care about render byte-equality across the upgrade**: regenerate `exports/` after the version bump. The version stamp and footer note differ otherwise.

### Out of scope (deferred)

- **`investor-update`** — sits in the spec's table but uses mixed selection logic for top-line metrics; orthogonal to the boolean filter and addressed in its own future spec.
- **Multi-tier priority (`priority: 1/2/3`)** — boolean is sufficient for now; revisit if it proves limiting.
- **Edge ordering by primary** — edges have their own `weight` field for similar purposes; different mechanism.
- **Materiality field unification** with the update-brief design — orthogonal concern, lives in its own future spec.

### Tests

411 passing (was 384 in v0.7.0; +27 new). Ruff clean.

---

## [0.7.0] — 2026-05-26

Document-driven intake. The first version cycle to make the *intake → render* loop work the other way around: instead of capturing knowledge and hoping the resulting MRD reads well, start from the MRD's section structure and let the doc drive what gets captured. Two CLI helpers, one shipped question manifest (MRD), one new intake sub-mode. Built for voice-dictated sessions where the operator rambles across topics; the LLM extracts the on-topic content and silently files stray facts into other sections of the same doc.

### Added

- **`src/company_brain/intake/`** — new package housing document-driven intake helpers. Public API: `load_manifest`, `list_manifests`, `filter_for_profile`, `compute_gaps`, `manifest_to_dict`, `gaps_to_dict`, plus typed dataclasses (`Manifest`, `Section`, `FeedsFrom`, `Question`, `SlotStatus`, `SectionGap`).
- **Question-manifest format** (`src/company_brain/intake/manifests/<doc>.yaml`) — declarative YAML describing a target document as an ordered list of sections, each with intent paragraph, profile gating, `feeds_from` slots (node-type + role + minimum count), and dictation-friendly question prompts. Hand-written; not derived from render code — manifests carry interview-time concerns (prompts, intents, completeness rules) that don't exist render-side.
- **`src/company_brain/intake/manifests/mrd.yaml`** — first shipped manifest. 9 interview sections (executive summary, vision and positioning, indications for use [medical-device], market and personas, market requirements, competitive landscape, regulatory landscape [medical-device], open questions, non-goals); sections 8 (evidence-vs-vision split) and 11 (sources bibliography) are computed at render time and aren't part of the interview. Profile gating drops the two medical-device sections on non-meddev vaults.
- **`cb describe-doc-questions <doc> [--path <vault>]`** — emit a question manifest as JSON. Without `--path`, the full manifest is returned. With `--path`, sections whose `profile_required` doesn't match the vault's active profile are dropped before emission.
- **`cb gaps-for-doc <doc> [--path <vault>]`** — emit a per-section gap report. Each section classifies as `complete` (every `feeds_from` slot at or above its `min`), `partial` (some nodes present but not all slots satisfied), or `empty` (no slot has any matching node). Role discriminators handled: `pillar` `positive`/`non-goal`, `decision` `rules-out`, `requirement` by `requirement_class`, `source` by `source_kind`.
- **`intake` skill: new `for-doc` sub-mode** documented in `skills/intake/SKILL.md`. Walks the target doc's sections in order, skipping `complete` ones (announced up front), confirming `partial` ones, posing the questions on `empty` ones. After each rambling answer the LLM extracts the on-topic content into the section's `captures` node type, silently files stray facts that match another section's `feeds_from`, and re-runs `gaps-for-doc` before the next section so later-section auto-fills get caught. Resumable — nodes are written as the session proceeds, so a stopped session resumes at the first still-empty section on the next run. Ends with a captured-summary, `cb validate`, and an offer to `cb render`.

### Tests

384 passing (346 baseline + 38 new). Coverage spans manifest loading (well-formed + 8 malformed-input error paths), profile filtering, gap detection against both shipped example vaults including role-discriminator correctness (positive-vs-non-goal pillars, rules-out decisions, market requirements), serialization round-trips, the two new CLI subcommands (happy paths + error paths + idempotency), and an empty-vault sanity check that every section lands as `empty`.

### Design choices

- **CLI subcommands are read-only.** Like the existing `describe-*`, `list-nodes`, `get-node` helpers, both new subcommands emit JSON for LLM consumption. The interview itself is LLM-driven, not CLI-driven — there's no `cb intake for-doc` command.
- **Stray-fact scope is narrow.** The LLM files a stray fact only when it matches another section's `feeds_from` in the active doc. Broader filing (any active node type) stays out for v1; if the pattern proves useful we can add it behind a `--liberal-stray` flag later.
- **One manifest in v0.7.0, more on demand.** The other 20 doc types add manifests as adopters surface the need. The pattern is data-driven, so each new manifest is a YAML file, not new code.

---

## [0.6.0] — 2026-05-25

Field-report polish. The first version cycle driven by operating a real medical-device vault (`AiM_Wiki`, ~61 nodes) and surfacing the rough edges that hadn't shown up in the example vaults. Every change here originated as a friction point flagged in production.

### Added

- **`cb maintain init-readme-markers`** — non-destructive marker injection for vaults whose README was scaffolded before the `<!-- cb:auto -->` convention landed. Inserts the marker pair at a sensible default location (between the first and second `##` heading, configurable via `--position`). All hand-curated content is preserved; the next `cb maintain rebuild-readme` populates the auto-block. The upgrade path that lets adopters move to the marker-based world without losing their README content.
- **`cb maintain init-gitignore-markers`** — symmetric command for the vault `.gitignore`. Prepends the `# cb:gitignore-managed` marker block to a legacy file; user-added rules (`node_modules/`, `*.mp4`, build artifacts, etc.) are preserved below the managed block. Future `cb scaffold --force` runs splice the managed block in place.
- **`cb scaffold --reset-branding`** — opt-in flag (used in combination with `--force`) that overwrites `_branding/colors.yaml` and `_branding/README.md` back to scaffold defaults. Without it, `--force` now skips the branding starters by design.

### Changed

- **`cb scaffold --force` is now safe to re-run on every upgrade.** Three behavioral shifts working together:
  - **README.** When the existing README has `<!-- cb:auto -->` markers, `--force` performs an in-place splice — the auto-block is refreshed from current vault state and everything outside the markers stays byte-identical to the user's hand-curated content. Legacy READMEs without markers still get the v0.5.0 full-overwrite (no content to preserve); the migration path is `cb maintain init-readme-markers` once.
  - **`.gitignore`.** Marker-aware splice on `--force`: only the block between `# cb:gitignore-managed START` and `END` is rewritten. User-added rules outside the markers survive. Legacy `.gitignore` without markers is preserved as-is (skipped, not clobbered).
  - **`_branding/`.** `colors.yaml` and `README.md` are no longer overwritten by `--force` alone — these are user-customized brand assets. Pass `--reset-branding` for explicit reset.
- **DOCX render is now byte-deterministic.** Two sources of churn normalized: docx core properties (`<dcterms:created>`, `<dcterms:modified>`, author, last_modified_by) are stamped to `generation_date` at midnight UTC / a stable string instead of wall-clock + OS user; and the underlying zip is re-packed with name-sorted entry order and a fixed (1980-01-01) per-entry timestamp. `cb render mrd --format docx --date <pinned>` now produces byte-identical bytes on every run, matching the idempotency contract for markdown and HTML.
- **README auto-section exports table is now filtered.** Skips files starting with `_` or `.`, skips `vault-graph*` (viewer convention; doesn't belong in `exports/`), and restricts to known doc extensions (`.md`, `.html`, `.docx`, `.pdf`, `.xlsx`, `.csv`). No more `_build_vault_graph.py` or other helpers crowding the table.
- **`cb scaffold --force` on a populated vault now refreshes the README auto-block from current vault state** instead of resetting it to the "0 nodes" empty-vault stub.

### Fixed

- `cb scaffold --force` was clobbering hand-curated README content outside the cb:auto markers (the entire point of the marker convention). Recovery was previously a `git restore`. Fixed via the in-place splice path above.
- `cb scaffold --force` was reverting `.gitignore` to the bare scaffold default, silently dropping user-added patterns (`node_modules/`, `*.app`, `*.mp4`, language artifacts). Fixed via marker-aware splice.
- "Latest exports" table in the README auto-section was listing helper scripts and the viewer output alongside real documents. Fixed via the filter rules above.
- DOCX bytes drifted between renders even when the visible content was unchanged (zip metadata + wall-clock core properties). Fixed via the determinism work above.

### Tests

346 passing, ruff clean. Net delta from v0.5.0: +33 tests, primarily covering marker preservation across all the new `--force` paths and the byte-equality assertion on DOCX output.

### Field-report status

All five friction points from the production AiM_Wiki vault session are resolved:

| # | Friction | Commit |
|---|---|---|
| 1 | `--force` clobbered README outside markers | `3bff716` |
| 2 | `--force` reset `.gitignore` to bare default | `e4619fd` |
| 3 | `--force` reset auto-section to "0 nodes" | `3bff716` |
| 4 | Exports table listed helpers / viewer output | `3bff716` |
| 5 | DOCX non-deterministic | `a84aef3` |

---

## [0.5.0] — 2026-05-25

The second-example milestone. Profile mechanism is now exercised by two profiles end to end. Onboarding documentation is complete.

### Added

- **`examples/saas-fictional/`** — second example vault using the `default` (industry-agnostic) profile. Fictional B2B SaaS engineering analytics company ("Loftwing"). ~30 hand-built nodes covering every active type in the default profile, with all 22 export formats committed under `examples/saas-fictional/exports/` as reference output.
- **`docs/adoption-guide.md`** — step-by-step walkthrough from `uv tool install` to a first generated MRD. Replaces the v0.1.0 placeholder.
- **`docs/profiles.md`** — explains the profile mechanism with worked examples of `medical-device` vs. `default`. Replaces the v0.1.0 placeholder.
- **`docs/competitive-archive.md`** — full documentation of the four-node pattern (`competitor` + `web-snapshot` source + `indication-for-use` + `regulatory-clearance`) and the queries it unlocks. Replaces the v0.1.0 placeholder.
- **CHANGELOG.md** (this file).
- `tests/test_saas_example.py` — 26 parametrized tests asserting the saas-fictional vault stays validatable, profile-correct, and renderable.

### Changed

- Version bump to `0.5.0` in `pyproject.toml` and `src/company_brain/__init__.py`. All example exports regenerated to carry the v0.5.0 footer.

### Tests

339 passing, ruff clean.

---

## [0.4.0] — 2026-05-25

Visualize, maintain, and the 19 doc scaffolds. The pipeline now goes end-to-end: scaffold → intake/atomize → query → render (21 doc types) → maintain → visualize.

### Added

- **`maintain` skill + `cb maintain` command group.** Four subcommands: `repair` (auto-fix filename-id mismatches, missing inverse edges, missing `controlled_document: false` on risk/IFU nodes), `decay` (half-life confidence decay on fact snapshots tied to volatile metrics; preserves original via `confidence_original` for idempotency), `audit` (read-only health summary), `rebuild-index` (regenerate `_system/INDEX.md`). `cb validate --fix` wires into the same repair pass; drops the v0.1.0 stub.
- **19 doc scaffolds via `cb render <doc-name>`** for: PID, project-charter, stakeholder-register, risk-register (medical-device), status-report, meeting-minutes, lessons-learned, business-plan, sales-battle-card, competitive-brief, ifu-comparison (medical-device), decision-log, press-release, investor-update, onboarding-doc, srd, srs, hrs, risk-brainstorm (medical-device). Each scaffold queries the right typed nodes, fills in what it can, and flags the output as a scaffold in the footer.
- **`visualize` skill + `cb viewer`.** Self-contained D3 HTML graph viewer. Three modes: `graph` (default, full force-directed), `ifu-chain` (medical-device only), `predicate-tree` (medical-device only). Branding palette feeds the CSS variables; template override at `_branding/templates/viewer.html.j2`.
- `sales-battle-card --competitor <id>` for per-competitor rendering; embeds competitor id in the output filename.
- `tests/test_maintain.py`, `tests/test_render_scaffolds.py`, `tests/test_viewer.py` — 104 new tests.

### Changed

- Version bump to `0.4.0`. All example exports regenerated.

### Tests

287 passing (was 171), ruff clean.

---

## [0.3.0] — 2026-05-24

Query, MRD, and one-pager. The first full round-trip from typed graph to generated planning document.

### Added

- **`query` skill + `cb list-nodes` + `cb get-node`.** Read-only JSON helpers that let the IB-style retrieval flow stay cheap (summary metadata via `list-nodes`, full node + edges-both-directions via `get-node`). Full `query/SKILL.md` describes pillar auto-injection, staged candidate selection, typed edge walks, citation discipline, and vision-vs-evidence flagging.
- **`doc-generate` MRD generator** — full implementation with profile-aware section inclusion, evidence-vs-vision split (walks `derived_from` edges to classify each claim node by source kind), IFU comparison matrix (medical-device), anti-decisions section (`## What This Rules Out` blocks from decisions + non-goal pillars), source bibliography with `source_kind` labels, controlled-document footer (medical-device only).
- **`doc-generate` one-pager generator** — short doc proving the framework is general. Picks primary product, highest-confidence positive pillar, first persona, primary feature, first customer-interview source. Degrades gracefully on sparse vaults.
- **Three output formats** — markdown (always), HTML (branded wrapper with CSS variables from `_branding/colors.yaml`, markdown→HTML via `markdown-it-py`), DOCX (small markdown-to-docx writer covering headings, paragraphs, bullets, blockquotes, tables, inline bold/code; heading colors from branding primary).
- **Branding integration** — `_branding/colors.yaml` overrides palette; `_branding/templates/<doc>.md.j2` overrides bundled template; `_branding/templates/html-wrapper.html.j2` overrides the HTML chrome.
- **Idempotency contract** — `cb render` produces byte-identical output for the same vault + pinned `--date`. Stable sort orders everywhere; generation date lives in exactly one footer line.
- `jinja2>=3.1` runtime dependency. `markdown-it-py` came in as a transitive dep through `rich`.
- Shared `vault.py` loader (extracted from `validator.py`) so render / query / maintain all share one parser.
- `tests/test_query_helpers.py`, `tests/test_render_mrd.py`, `tests/test_render_one_pager.py`, `tests/test_render_formats.py` — 49 new tests.

### Changed

- Version bump to `0.3.0`. Example MRD / one-pager / HTML / DOCX committed under `examples/meddev-fictional/exports/` as reference output.
- Full `query/SKILL.md` and `doc-generate/SKILL.md` replace the v0.1.0 placeholders.

### Tests

171 passing (was 122), ruff clean.

---

## [0.2.0] — 2026-05-24

Intake and atomize. Vault content can now be authored by skills rather than only by hand.

### Added

- **`intake` skill** — conversational capture into typed nodes. Sub-modes: `vision` (dictation-friendly six-phase flow), `product`, `persona`, `competitor`, `competitor-ifu`, `competitor-clearance`, `competitor-snapshot`, `metric`, `meeting-notes`, `risk` (medical-device), `clearance` (medical-device).
- **`atomize` skill** — ingest existing documents into typed nodes with provenance. Formats: markdown / plain text (direct read), Word (`python-docx`), PDF (`pdfplumber`), interview transcripts (timestamp recognition), image screenshots (Claude vision). Recognizes known skill-output structures (`competitor-profiling`, `customer-research`, `write-spec`, etc.) and routes content accordingly. Special handling for FDA 510(k) summary PDFs.
- **`cb describe-profile`** — JSON description of the active profile in a vault, or by name. Used by intake/atomize to stay aligned with the schema.
- **`cb describe-node <type>`** — JSON description of one node type's spec including extra-required-fields. Accepts `--path` for active-in-this-vault verification.
- **`cb extract <file>`** — text extraction for `.docx` and `.pdf`. Used by atomize.
- **`cb install-skills`** — symlinks the seven skills into `~/.claude/skills/` (or `--target`). Idempotent; conflict-aware.
- Schema bump: `requirement_class` accepts `software` and `hardware` alongside `market` / `user` / `system` (enables future SRS / HRS doc generators).
- `tests/test_intake_helpers.py`, `tests/test_install_skills.py`, `tests/test_cli_describe_node.py` — 20 new tests.

### Changed

- Full `intake/SKILL.md` and `atomize/SKILL.md` replace the v0.1.0 placeholders.

---

## [0.1.0] — 2026-05-21

Schema and architect — the foundation.

### Added

- **Schema package** (`src/company_brain/schema/`): node types (30 across epistemic / entity / profile-conditional categories), edge types (10), source kinds (14), industry profiles (`default`, `medical-device`, plus reserved slots for `saas` / `hardware` / `services`), frontmatter spec.
- **`vault-architect` skill + `cb scaffold`** — creates a valid empty vault for a given profile. Writes `_system/PROFILE.md`, `NODE-TYPES.md`, `EDGE-TYPES.md`, `FRONTMATTER-SCHEMA.md` (rendered from the schema package), `_branding/colors.yaml` starter, vault-level `.gitignore` and `README.md`. Runs `git init` and creates the initial commit by default (`--no-git` opts out).
- **`cb validate`** — checks every node markdown file against the schema. Reports broken edges, missing required fields, duplicate ids, unknown types, folder/type mismatches, filename/id mismatches, missing source-kinds, invalid requirement-class / volatility-class, controlled-document violations in risk/IFU folders, edge-weight-out-of-range, and more.
- **`examples/meddev-fictional/`** — hand-built medical-device example vault (fictional Vitalisens ambulatory cardiac monitor + replaceable pad). Exercises every active node type in the medical-device profile, including the IFU history chain, the 510(k) predicate chain, decisions with `## What This Rules Out`, non-goal pillars, the controlled-document boundary.
- Docs scaffolds: `docs/controlled-document-boundary.md` (complete), `docs/schema.md` (complete), `docs/profiles.md`, `docs/adoption-guide.md`, `docs/competitive-archive.md` (placeholders pending their respective milestones).
- Public repository at `github.com/nemock/company-brain` under MIT license, banner notes pre-1.0 / under-active-development.
- GitHub Actions CI: install via uv, ruff check, pytest, all three Python versions (3.10, 3.11, 3.12).
- 75 tests.

### Project conventions established

- One commit per logical sub-piece, direct to `main`.
- One commit message per sub-piece naming the milestone step.
- Tests must remain green before push; CI re-validates on the 3.10 / 3.11 / 3.12 matrix.
- Output idempotency: anything generated by `cb` is deterministic given the same inputs.

---

## Pre-v0.1.0

Scaffolding only. No tagged releases.
