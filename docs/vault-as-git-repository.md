# The vault as a git repository

A company-brain vault is an ordinary git repository full of markdown files. A teammate gets the vault the way they'd get any repo, and a change to the company's knowledge arrives as a commit you can read, review and revert. The one decision to understand is which files go into history: everything a teammate needs to read or to reproduce the vault's documents, and none of the local caches `cb` rebuilds for itself.

## What scaffold sets up

`cb scaffold` runs `git init` on a `main` branch and makes one commit containing the empty skeleton. Pass `--no-git` to skip that. If the folder is already inside a git repository, scaffold leaves git alone.

Scaffold also writes two files that keep merges clean. The `.gitignore` lists the files `cb` rebuilds on demand. Company-brain owns the rules between its `cb:gitignore-managed` markers and refreshes them on upgrade. Rules you add above or below the markers are never touched. The `.gitattributes` holds one rule, for the vault log (see [Why the log uses union merge](#why-the-log-uses-union-merge)). If the vault already has a `.gitattributes`, scaffold appends that rule and leaves the rest alone.

To share the vault, push it anywhere git can go:

```bash
git remote add origin <url>
git push -u origin main
```

## What's committed and what isn't

Generated documents in `exports/` are committed because colleagues without company-brain read them there. `INDEX.md` and the search index are ignored because any copy of `cb` rebuilds them in seconds, and committing them would put a conflict in nearly every merge.

| Path | In git? | Why |
|---|---|---|
| Node files (`pillars/`, `decisions/`, `entities/`, ...) | Yes | They're the knowledge. |
| `sources/` and `_attachments/` | Yes | Provenance. A claim is only as good as the source you can still open. Attachments can get large; add `_attachments/` to `.gitignore`, outside the managed markers, if your git host can't take them. |
| `exports/` | Yes | Readers without company-brain use them. A render is identical for the same vault and date, so an export diff shows a content change. |
| `_branding/` | Yes | Shared across the team. |
| `_system/PROFILE.md`, `NODE-TYPES.md`, `EDGE-TYPES.md`, `FRONTMATTER-SCHEMA.md` | Yes | Rendered from the schema. They change only when you upgrade company-brain. |
| `_system/LOG.md` | Yes | The record of what was ingested, captured and changed. Union-merged, so it never conflicts. |
| `_system/INDEX.md` | No | Rebuilt by `cb maintain repair`. Every capture touches it. |
| `_system/cb-index.sqlite` | No | The search index. `cb search` rebuilds it whenever a node file changes, and it's safe to delete. |

## Working as a team

Each person works on a branch. They capture new knowledge or ingest documents (the skills' word for reading a document into nodes), run `cb validate`, and open a pull request. The reviewer reads the diff of the node files, which is where a wrong claim or a missing source shows up, and merges.

Most changes merge cleanly because each claim lives in its own file, and two people adding different competitors touch different files. A conflict means two people edited the same node. Resolve it like any markdown conflict by keeping the version that's true. If neither version is clearly right, keep both claims as separate nodes and join them with a `contradicts` edge.

Edits to the same node become rarer when changed knowledge goes into a new node. When a fact changes, the new version is written as a new node with a `supersedes` edge pointing at the old one, which stays in the vault as history ([how this works](schema.md#change-over-time)). Two people updating the same price each add a new file, and those only collide if both pick the same id. Run `cb maintain repair` on `main` after merging, not on branches: repair edits the old node (it adds the `superseded_by` edge and the end date), and two branches editing it would conflict. If both new nodes survive the merge, both are current, so the reviewer has one supersede the other, or joins them with a `contradicts` edge if they disagree.

Validation and rendering keep the shared copy consistent. Run `cb validate` before you push, so a broken edge or a missing field never reaches a teammate. And after a merge that changes nodes a document draws on, run `cb render` on `main` and commit the exports, so `exports/` always matches the nodes.

## Why the log uses union merge

Every capture, ingest and repair appends a few lines to the end of `_system/LOG.md`. When two branches each append an entry, git's default merge sees two different edits at the same spot and stops with a conflict. The `union` merge driver keeps the lines from both sides. For a file that only grows at the end, that's what you want. The two entries may land in either order, which the log tolerates because each carries its own date.

Union merge is safe here only because nobody rewrites old log entries. Don't apply it to node files. A disagreement about a claim should stop the merge and get a person's decision.

## Upgrading company-brain in a shared vault

After upgrading the tool, one person runs:

```bash
cb scaffold --force
cb validate --strict      # --strict also checks which entities are marked primary
```

The first command refreshes the schema docs in `_system/` and the managed parts of `.gitignore` and `.gitattributes`. It also rebuilds the vault README's auto-generated section, the block between its `cb:auto` markers that lists what the vault holds. It doesn't touch nodes, exports, branding or anything written outside those markers. Review the diff, commit it as its own change, and everyone else picks it up on their next pull.

## Without company-brain installed

A teammate who only reads can clone the vault and stop there. Every node is a markdown file that opens in any editor or in Obsidian, and the latest documents sit in `exports/`. Installing company-brain is only needed to capture, ingest, search or render.
