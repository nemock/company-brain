# User guide

A company-brain vault stores what your company knows as small markdown files called nodes. Each node holds one claim, has a type (a decision, a fact, a competitor) and links to the evidence behind it. The vault stays useful as long as three habits hold: every claim goes in with a type and a source, a change goes into a new node that leaves the old one in place as history, and every planning document is generated from the vault.

If you haven't set up a vault yet, start with the [adoption guide](adoption-guide.md), which takes you from install to a first generated document in about half an hour. This guide assumes Claude Code with the company-brain skills installed (`cb install-skills`); the skills are instructions Claude Code follows when your request matches them, and they do most of the typing. Where a `cb` command does the same job, it's shown alongside.

## How a vault thinks

A vault holds one claim per file. "We sell to adult ambulatory cardiac patients" is a pillar. "We chose 7-day pad wear over 14-day" is a decision. "89% of the Q1 trial cohort still had the pad attached at day 1" is a fact. Each file starts with a block of YAML settings, called frontmatter, and continues with ordinary prose.

Here is a decision from the bundled medical-device example, trimmed:

```yaml
---
id: decision-003-7-day-wear-not-14-day
title: "Decision 003: 7-Day Pad Wear Time"
type: decision
summary: "Vitalisens Pad is rated for 7 days of continuous wear. We will not pursue a 14-day variant in v1."
confidence: 0.88
verified_at: 2026-05-21
edges:
  - target: pillar-disposable-pad-business-model
    type: supports
  - target: pattern-pad-adhesion-failure-precedes-data-dropout
    type: derived_from
---
```

The `summary` is one line that lets you, or an agent, decide whether to open the file at all. The `confidence` and `verified_at` fields say how far to trust the claim and when someone last checked it. The `edges` connect the decision to other nodes: `derived_from` points at the evidence it rests on, and `supports`, `contradicts`, `depends_on` and the rest say how claims relate to each other.

Ask "why 7-day wear?" and the answer walks from the decision to the adhesion pattern it derives from, then to the trial data behind that pattern. Ask "what rests on this customer interview?" and it walks the other way.

Sources are the evidence itself: a transcript, an FDA filing, a market report, a founder's written thesis. A source is never edited after capture, and each one declares a `source_kind`. That kind is how a generated market requirements document (MRD) tells founder vision apart from measured evidence.

Pillars are the company's standing principles, including what it has decided not to do ("we do not pursue pediatric use"). A pillar marked `auto_inject: true` loads into any answer on a topic it lists in `applicable_when`, so a question about pediatric plans surfaces the non-goal first.

Decisions record one choice and the options it closes off. The `## What This Rules Out` section is the part people forget to write down and most need later.

Every node type and field is listed in [schema.md](schema.md).

## Getting knowledge in

### From conversation

In Claude Code, inside the vault folder, say what you know:

> Capture a competitor: PulseGuard Medical at https://pulseguard-medical.example.com.

> I just finished a meeting with the cardiology team. Here are the notes: ...

> Let's do a vision intake. I'll dictate.

The `intake` skill works out what kind of knowledge you're giving it, drafts typed nodes from your answers and puts them in front of you for review. It also saves what you said as a source node and links every claim back to it.

When you're preparing a specific document, let the document drive the interview:

> Let's do an intake for the MRD.

The intake skill checks which MRD sections the vault can already fill and asks only about the gaps. `cb gaps-for-doc mrd` prints the same check without the interview.

### From documents you already have

> Atomize `~/Downloads/board-deck-q3.pdf` into this vault.

The `atomize` skill stores the document as a source node, pulls out the claims in it, and proposes them as typed nodes for your review. It reads Word, PDF, markdown, plain text, transcripts and screenshots. Before proposing a node it searches the vault, and when the document has a newer figure for something already captured, it files the new figure as the old one's successor (see [When something changes](#when-something-changes)). `cb extract <file>` shows the text it works from.

### One claim per node, and a source for each

Keep one claim per node. A node that says three things can't be cited for one of them, and can't be superseded when only one of them changes.

Give every claim a source. When the only source is your own judgment, capture that as a source too, as a `founder-vision` or `domain-expertise` source; the MRD then labels the claims resting on it as bets. The audit, covered below, lists every claim with no source at all.

## Getting answers out

### Asking questions

> Why did we decide to be Rx-only?

> What are we explicitly not doing?

> Which claims in the vault are vision-driven, and which are backed by evidence?

The `query` skill starts with the pillars that match your question. Then it searches for candidate nodes, reads them and follows their edges. Every claim in its answer carries the id of the node it came from, in square brackets. It warns you when a supporting node has low confidence, hasn't been checked in a long time, or has been replaced by a newer one, and it tells you when the vault doesn't hold the answer.

Some answers take several searches to assemble, like a comparison across competitors or a trace through several decisions. For those, the skill offers to save the answer as a note linked to everything it cited. Say yes and the note joins the vault: the next person who asks finds it, and it comes up for review when the evidence under it changes.

### Searching and walking the graph yourself

```bash
cb search "pad adhesion failure"                 # ranked matches with snippets
cb search "pediatric" --type question            # only one node type
cb get-node decision-003-7-day-wear-not-14-day   # one node, with edges in both directions
cb neighbors decision-003-7-day-wear-not-14-day --depth 2
cb neighbors source-fda-510k-summary-K231234-cardiotrace --direction in -e derived_from
```

`cb search` ranks nodes by how well their words match yours, and a match in a title or summary counts for more than one in the body. Search for the nouns that matter, like "pad adhesion" or "seat price". `cb neighbors` follows edges outward, up to three links from the starting node; `--direction in` with `-e derived_from` lists everything that rests on a source.

These commands print JSON, the format the skills read. Pipe through `jq` if you're reading it yourself.

### From other AI tools

Claude Desktop, Cursor and many other AI tools can call outside tools through MCP, the Model Context Protocol. Register a vault with one of them and it can query the vault directly. For Claude Code:

```bash
claude mcp add company-brain -- cb mcp serve --path /abs/path/to/vault
```

Other tools take the same command in their MCP settings; the [README](../README.md#query-from-any-mcp-client) shows the JSON. The server can only read, and only the vault named when it starts. It gives the connecting model the same steps the `query` skill follows, so its answers cite node ids too.

## When something changes

Companies change their minds, and the price you quoted in March isn't the price in July. The vault keeps both, so it can still answer "what did we believe in March?" and reproduce a document generated then.

The easy way is to tell the intake skill: "our seat price went up to $55 in July." It writes a new node for the new price and points it at the old one:

```yaml
---
id: fact-seat-price-2026-h2
title: "Seat price, from July 2026"
type: fact
valid_from: 2026-07-01
edges:
  - target: fact-seat-price-2026-h1
    type: supersedes
    note: "Price raised after the Q2 pricing review."
---
```

If you write the node by hand, run `cb maintain repair` afterwards. Repair adds the matching `superseded_by` edge to the old node and sets its `valid_until` to `2026-07-01`. The old node keeps its text and its edges, but it's no longer current.

From then on, `cb search`, `cb list-nodes` and `cb neighbors` mark every node `current: true` or `false`, and search lists current nodes first. Two flags look backwards in time:

```bash
cb search "seat price" --current-only                       # what holds today
cb search "seat price" --as-of 2026-03-01 --current-only    # what held on March 1
```

Generated documents also use only current nodes. An MRD rendered today quotes the new price, and one rendered with `--date 2026-03-01` quotes the old one. The audit also flags any current node that still derives from the old price, so a decision built on it gets a second look.

Supersede a node only when its claim stopped being true. Last quarter's metric snapshot stays true for last quarter, so this quarter's number goes in a new dated fact with no `supersedes` edge. And when two sources disagree and you can't tell which is newer, leave both current and join them with a `contradicts` edge until the evidence settles it.

## Producing documents

The documents are where all of this pays off. Each one is generated from the nodes that are current on its date.

```bash
cb render mrd                          # exports/MRD.md
cb render mrd --format docx            # exports/MRD.docx
cb render one-pager --format html
cb render sales-battle-card --competitor competitor-pulseguard-medical
cb render decision-log
```

There are 21 document types. The MRD and the one-pager are complete. The other 19 are scaffolds: they fill in what the vault knows, and where it knows nothing they leave a bracketed placeholder that names the intake to run. `cb render --help` lists them all, or ask the `doc-generate` skill for a document by name.

Rendered documents land in `exports/`, and nobody edits them by hand. To change what a document says, change the nodes and render again. The same vault rendered with the same `--date` produces identical bytes, so a diff of `exports/` shows only content changes. Render again whenever the nodes behind a document change, and before you hand a document to anyone.

Put a logo and colors in `_branding/` and every HTML and docx render picks them up. To change a document's structure, copy its template into `_branding/templates/` and edit the copy.

## Keeping the vault healthy

After a capture session, or weekly in an active vault, run:

```bash
cb validate               # schema errors: broken edges, missing fields, bad dates
cb maintain repair        # fixes problems that have one right answer, rebuilds INDEX.md
cb maintain audit         # read-only health report
```

Repair touches only what's unambiguous: a file named differently from its id, a missing reverse edge, a replaced node with no end date. It leaves everything else to you.

The audit lists the nodes behind each problem it finds:

- nodes with no edges at all, which no walk of the graph can reach;
- sources that no claim derives from;
- claims with no source;
- links and node ids in a body that name a node that doesn't exist;
- links to a node that has no edge to or from the linking node;
- current claims that rest on a superseded or expired node;
- every explicit contradiction, so someone re-checks it;
- nodes nobody has verified in six months (`--stale-after-months` changes that), each shown with its `staleness_signal`, the note saying what would make it stale.

Once a month, ask Claude Code:

> Run a lint pass on this vault.

The `maintain` skill works through the audit and adds two checks that need reading: claims that contradict each other with no `contradicts` edge, and companies, products or people mentioned across several nodes with no node of their own. It proposes each fix and changes nothing until you agree.

A fact tied to a metric gets less trustworthy as it ages, and faster when the metric moves fast, like weekly active users. `cb maintain decay` halves such a fact's confidence every 1, 6 or 24 months, depending on how volatile the metric is marked.

### The log

`_system/LOG.md` is the vault's history. The skills add an entry for every document ingested, intake session, saved answer and lint pass, and `cb maintain repair` and `decay` add one whenever they change a node. Each entry carries a date and the nodes it touched.

```bash
cb log show                            # the 10 most recent entries
cb log show --kind ingest --limit 20
cb log add --kind decision --title "Board approved EU-first launch" --node decision-012-eu-first
```

Coming back to a vault after a few weeks, read the log first.

## Working as a team

The vault is a git repository, and a team shares it the same way it shares code. One routine above changes on a team: run `cb maintain repair` on `main` after merging, not on each branch, because repair edits the superseded node and two branches editing it would conflict. [Vault as a git repository](vault-as-git-repository.md) covers the workflow, what's committed and what's ignored, how the log avoids merge conflicts, and how to upgrade company-brain in a shared vault.

## When something goes wrong

**`cb validate` reports `edge-target-unresolved`.** A node points at an id that doesn't exist, usually a typo or a node nobody captured. Fix the id, or capture the missing node.

**Search doesn't find a node you know is there.** Search matches words, so try the words the node uses, or list the type with `cb list-nodes --type <type>`. `cb index` rebuilds the search index, though `cb search` already rebuilds it whenever a node file changes.

**A generated document is missing something.** `cb gaps-for-doc <doc>` shows which sections lack inputs. A node that has been superseded, or whose `valid_until` has passed, is left out on purpose.

**An answer cites a node that's out of date.** `cb get-node <id>` includes a `temporal` block saying whether the node is current and what replaced it. If nothing replaced it but something should have, capture the new version as described in [When something changes](#when-something-changes).

**`cb search` fails with an FTS5 error.** FTS5 is SQLite's full-text search extension, and your Python's copy of SQLite lacks it. Reinstall company-brain under a Python from python.org, Homebrew or uv, which all include it.

## Command reference

| Command | What it does |
|---|---|
| `cb scaffold --profile <name> --path <dir>` | Create a vault. `--force` refreshes generated files after an upgrade. |
| `cb validate [--fix] [--strict]` | Check the vault against the schema. `--fix` runs repair first. |
| `cb search "<query>"` | Ranked full-text search. `--type`, `--namespace`, `--limit`, `--all-terms`, `--current-only`, `--as-of`. |
| `cb list-nodes` | Node summaries. `--type`, `--namespace`, `--auto-inject-only`, `--source-kind`, `--current-only`, `--as-of`. |
| `cb get-node <id>` | One node with its body and edges in both directions. |
| `cb neighbors <id>` | Walk edges. `--depth 1-3`, `--direction in/out/both`, `-e <edge-type>`, `--as-of`. |
| `cb render <doc>` | Generate a document. `--format markdown/html/docx`, `--date`, `--out`, `--competitor`. |
| `cb gaps-for-doc <doc>` | Which sections of a document the vault can fill. |
| `cb maintain repair` | Fix what has one right answer. `--dry-run` to preview. |
| `cb maintain audit` | Health report and lint findings. `--json`, `--stale-after-months`. |
| `cb maintain decay` | Age the confidence of facts tied to volatile metrics. |
| `cb log show` / `cb log add` | Read or append the vault log. |
| `cb viewer` | Interactive HTML graph of the vault. |
| `cb mcp serve --path <vault>` | Serve the vault to MCP clients, read-only. |
| `cb describe-profile`, `cb describe-node <type>` | Print the schema for a profile or node type. |
| `cb extract <file>` | Text from a Word or PDF file. |
| `cb install-skills` | Link the skills into Claude Code. |

Every command takes `--path <vault>` and defaults to the current folder. `cb <command> --help` shows all options.
