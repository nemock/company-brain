"""company-brain CLI.

This is the typer-based command framework. Subcommands are registered against
the ``app`` Typer instance below as they land per the roadmap:

  - cb scaffold          (v0.1.0 — implemented)
  - cb validate          (v0.1.0 — implemented)
  - cb describe-*        (v0.2.0 — implemented)
  - cb extract           (v0.2.0 — implemented)
  - cb install-skills    (v0.2.0 — implemented)
  - cb list-nodes        (v0.3.0 — implemented)
  - cb get-node          (v0.3.0 — implemented)
  - cb render <doc>      (v0.3.0 — implemented)
  - cb viewer            (v0.4.0 — implemented)
  - cb index / search / neighbors  (v1.0.0 — SQLite FTS5 search + graph walk)
  - cb mcp serve         (v1.0.0 — read-only stdio MCP server)
  - cb log add / show    (v1.0.0 — the vault log)
  - cb fetch <url>       (v1.x)
  - cb intake-510k <K>   (v1.x)
  - cb prune-snapshots   (v1.x)
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import typer

from . import __version__
from .index import MAX_NEIGHBOR_DEPTH, SearchIndexError, build_index, neighbors, search
from .install_skills import SkillSourceError, install_skills as install_skills_fn
from .intake import (
    ManifestError,
    UnknownDocError,
    compute_gaps,
    filter_for_profile,
    gaps_to_dict,
    list_manifests,
    load_manifest,
    manifest_to_dict,
)
from .intake_helpers import (
    ExtractError,
    ProfileLookupError,
    UnknownNodeTypeError,
    UnsupportedFormatError,
    describe_node,
    describe_profile,
    extract_text,
    to_json,
)
from .maintain import (
    audit as maintain_audit,
    decay as maintain_decay,
    init_gitignore_markers as maintain_init_gitignore_markers,
    init_readme_markers as maintain_init_readme_markers,
    rebuild_index as maintain_rebuild_index,
    rebuild_readme as maintain_rebuild_readme,
    repair as maintain_repair,
)
from .mcp_server import serve as mcp_serve
from .query_helpers import NodeNotFoundError, get_node, list_nodes
from .render import (
    ScaffoldProfileError,
    list_scaffold_names,
    render_mrd,
    render_one_pager,
    render_scaffold,
)
from .scaffold import ProfileNotFoundError, scaffold as scaffold_vault
from .temporal import current_view
from .schema import PROFILE_SPECS
from .validator import VaultNotFoundError, summarize, validate
from .vault import load_vault
from .vault_log import KNOWN_KINDS as KNOWN_LOG_KINDS
from .vault_log import append_entry as append_log_entry
from .vault_log import read_entries as read_log_entries
from .viewer import VIEW_MODES, ViewerProfileError, render_viewer

app = typer.Typer(
    name="cb",
    help=(
        "company-brain — AI-native company knowledge graph.\n\n"
        "Run `cb <command> --help` for details on any subcommand."
    ),
    no_args_is_help=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


_BANNER = f"""company-brain {__version__}

Run `cb --help` to see available subcommands.

See:
  https://github.com/nemock/company-brain
  ROADMAP.md for milestone sequencing
  PRD.md for design
"""


_VALID_PROFILES = sorted(p.name for p in PROFILE_SPECS)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def root(
    ctx: typer.Context,
    version: bool = typer.Option(
        False,
        "-V",
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show version and exit.",
    ),
) -> None:
    """company-brain CLI.

    When invoked with no subcommand, prints the pre-development banner. As
    subcommands land in v0.1.0+, they appear in `cb --help`.
    """
    if ctx.invoked_subcommand is None:
        typer.echo(_BANNER, nl=False)


@app.command("scaffold")
def scaffold_command(
    profile: str = typer.Option(
        ...,
        "--profile",
        "-p",
        help=f"Industry profile. One of: {', '.join(_VALID_PROFILES)}.",
    ),
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Created if missing. Defaults to the current directory.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help=(
            "Regenerate _system/*.md, .gitignore, and README.md even when "
            "they already exist. .gitignore regeneration is marker-aware: "
            "only the block between cb:gitignore-managed markers is "
            "rewritten; user-added rules outside the markers are preserved. "
            "Legacy .gitignore without markers is preserved as-is — run "
            "`cb maintain init-gitignore-markers` to upgrade. "
            "_branding/colors.yaml and _branding/README.md are NOT "
            "overwritten by --force alone; pass --reset-branding too."
        ),
    ),
    reset_branding: bool = typer.Option(
        False,
        "--reset-branding",
        help=(
            "In combination with --force, also overwrite "
            "_branding/colors.yaml and _branding/README.md back to the "
            "scaffold defaults. Use this only when you want to discard "
            "vault-level brand customizations."
        ),
    ),
    git: bool = typer.Option(
        True,
        "--git/--no-git",
        help=(
            "Initialize the vault as a git repository (default). Runs "
            "`git init` and creates an initial commit. Pass --no-git to "
            "scaffold without touching git (useful for example vaults "
            "that live inside another git repo, or for users without git)."
        ),
    ),
) -> None:
    """Scaffold a new company-brain vault.

    Creates the folder tree for the chosen profile, plus ``_attachments/``,
    ``_branding/``, ``exports/``, and the ``_system/`` reference files
    (PROFILE.md, INDEX.md, NODE-TYPES.md, EDGE-TYPES.md,
    FRONTMATTER-SCHEMA.md). Writes a vault-level ``.gitignore`` and
    ``README.md``. By default, runs ``git init`` and creates an initial
    commit so the vault is ready to push to GitHub / GitLab / Bitbucket /
    any git host.

    Does not write node content. Use the ``intake`` or ``atomize`` skill for
    that, then ``cb validate`` to check the vault.
    """

    try:
        result = scaffold_vault(
            path.resolve(),
            profile,
            force=force,
            reset_branding=reset_branding,
            init_git=git,
        )
    except ProfileNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except NotADirectoryError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    typer.echo(f"Scaffolded company-brain vault at {result.vault_path}")
    typer.echo(f"  profile:           {result.profile_name}")
    typer.echo(f"  folders created:   {result.folder_count}")
    typer.echo(f"  files written:     {result.file_count}")
    if result.files_skipped:
        typer.secho(
            f"  files skipped:     {len(result.files_skipped)} (existed; pass --force to regenerate)",
            fg=typer.colors.YELLOW,
        )

    if git:
        if result.git_initialized and result.git_initial_commit:
            typer.echo(f"  git:               initialized; initial commit {result.git_initial_commit[:10]}")
        elif result.git_initialized:
            typer.echo("  git:               initialized")
        elif result.git_skipped_reason:
            typer.secho(
                f"  git:               skipped ({result.git_skipped_reason})",
                fg=typer.colors.YELLOW,
            )
    else:
        typer.echo("  git:               disabled (--no-git)")

    typer.echo("")
    typer.echo("Next steps:")
    if git and result.git_initialized:
        typer.echo("  - Add a remote: `git remote add origin <url>` then `git push -u origin main`.")
    typer.echo("  - Add knowledge via the `intake` or `atomize` skill.")
    typer.echo("  - Run `cb validate` (lands in v0.1.0 step 4).")


@app.command("validate")
def validate_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory to validate. Defaults to the current directory.",
    ),
    fix: bool = typer.Option(
        False,
        "--fix",
        help=(
            "Run the maintain skill's auto-repair pass before validating. "
            "Fixes filename-id mismatch, missing inverse edges, "
            "missing controlled_document:false on risk/IFU nodes, and "
            "regenerates _system/INDEX.md. Errors that need human input "
            "(unknown types, duplicate ids, broken edge targets) are left "
            "for you to address."
        ),
    ),
    strict: bool = typer.Option(
        False,
        "--strict",
        help=(
            "Emit additional warnings tied to the `primary` frontmatter "
            "field: multiple primaries in the same (type, namespace) pair, "
            "and rendered output in exports/ for a primary-selecting "
            "generator with no primary of the relevant type marked. "
            "Neither blocks the render or fails validation."
        ),
    ),
) -> None:
    """Validate a company-brain vault against the schema.

    Loads every node markdown file in the vault, parses frontmatter, and
    runs schema checks. Reports errors and warnings, then exits non-zero
    if any errors were found.

    Vault must contain ``_system/PROFILE.md`` declaring an active profile;
    otherwise the path is not recognized as a vault.
    """

    vault_path = path.resolve()

    if fix:
        try:
            repair_result = maintain_repair(vault_path, dry_run=False)
        except VaultNotFoundError as exc:
            typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc
        if repair_result.actions or repair_result.index_rebuilt:
            typer.secho(
                f"Auto-fix: {len(repair_result.actions)} change(s)"
                + (", INDEX.md regenerated." if repair_result.index_rebuilt else "."),
                fg=typer.colors.GREEN,
            )
            for action in repair_result.actions:
                typer.echo(
                    f"  {action.code}  {action.node_id}  ({action.path}): {action.detail}"
                )
            typer.echo("")

    try:
        issues = validate(vault_path, strict=strict)
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    # Stable sort by severity (errors first), then code.
    severity_order = {"error": 0, "warning": 1, "info": 2}
    issues_sorted = sorted(issues, key=lambda i: (severity_order.get(i.severity, 99), i.code, str(i.path or "")))

    colors = {
        "error": typer.colors.RED,
        "warning": typer.colors.YELLOW,
        "info": typer.colors.CYAN,
    }

    for issue in issues_sorted:
        prefix = typer.style(
            f"[{issue.severity}]", fg=colors.get(issue.severity, typer.colors.WHITE)
        )
        loc = f" ({issue.path})" if issue.path else ""
        nid = f" {issue.node_id}" if issue.node_id else ""
        typer.echo(f"{prefix} {issue.code}{nid}{loc}: {issue.message}")

    counts = summarize(issues)
    typer.echo("")
    typer.echo(
        f"Summary: {counts.get('error', 0)} error(s), "
        f"{counts.get('warning', 0)} warning(s), "
        f"{counts.get('info', 0)} info."
    )

    if counts.get("error", 0) > 0:
        raise typer.Exit(code=1)


@app.command("describe-node")
def describe_node_command(
    type_name: str = typer.Argument(
        ...,
        metavar="TYPE",
        help="Node type name (e.g. 'pillar', 'indication-for-use').",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-P",
        help=(
            "Optional vault path. When provided, emits a stderr warning if the "
            "node type is not active in the vault's profile. The JSON description "
            "is still printed (the schema itself is profile-agnostic)."
        ),
    ),
) -> None:
    """Print a JSON description of a node type, including folder and required fields.

    Read-only. Consumed by the intake/atomize skills to stay aligned with
    the schema without re-implementing it.
    """

    try:
        spec = describe_node(type_name)
    except UnknownNodeTypeError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    if path is not None:
        try:
            profile_data = describe_profile(vault_path=path.resolve())
        except ProfileLookupError as exc:
            typer.secho(
                f"warning: --path provided but vault profile could not be read: {exc}",
                fg=typer.colors.YELLOW,
                err=True,
            )
        else:
            active_names = {t.get("name") for t in profile_data.get("active_node_types", [])}
            if type_name not in active_names:
                typer.secho(
                    f"warning: '{type_name}' is not active in profile "
                    f"'{profile_data.get('profile')}' at {path}.",
                    fg=typer.colors.YELLOW,
                    err=True,
                )

    typer.echo(to_json(spec))


@app.command("describe-profile")
def describe_profile_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory to read PROFILE.md from. Ignored if --name is set.",
    ),
    name: str | None = typer.Option(
        None,
        "--name",
        "-n",
        help="Profile name to describe directly (e.g. 'medical-device'). Bypasses PROFILE.md read.",
    ),
) -> None:
    """Print a JSON description of a profile, including its active node types.

    Reads the active profile from the vault's `_system/PROFILE.md` by default,
    or describes a profile by name when `--name` is provided. Read-only.
    """

    try:
        if name is not None:
            data = describe_profile(profile_name=name)
        else:
            data = describe_profile(vault_path=path.resolve())
    except ProfileLookupError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(to_json(data))


@app.command("extract")
def extract_command(
    file: Path = typer.Argument(
        ...,
        metavar="FILE",
        help="Path to a .docx or .pdf file to extract text from.",
    ),
) -> None:
    """Extract text from a .docx or .pdf to stdout.

    Used by the `atomize` skill to ingest binary documents. For markdown,
    plain text, or transcripts, read the file directly. For images, use
    Claude's native vision capabilities. Read-only.
    """

    try:
        text = extract_text(file)
    except UnsupportedFormatError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except ExtractError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(text, nl=False)


_RENDER_FIRST_CLASS = ("mrd", "one-pager")
_RENDER_FORMAT_CHOICES = ("markdown", "html", "docx")


def _all_render_choices() -> tuple[str, ...]:
    return _RENDER_FIRST_CLASS + tuple(list_scaffold_names())


@app.command("render")
def render_command(
    doc: str = typer.Argument(
        ...,
        metavar="DOC",
        help=(
            "Document to render. v0.3.0 first-class: mrd, one-pager. v0.4.0 "
            "scaffolds: pid, project-charter, stakeholder-register, "
            "risk-register, status-report, meeting-minutes, lessons-learned, "
            "business-plan, sales-battle-card, competitive-brief, "
            "ifu-comparison, decision-log, press-release, investor-update, "
            "onboarding-doc, srd, srs, hrs, risk-brainstorm."
        ),
    ),
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
    out: Path | None = typer.Option(
        None,
        "--out",
        "-o",
        help=(
            "Output path. Defaults to <vault>/exports/<doc>.<ext> where "
            "ext is .md / .html / .docx per --format."
        ),
    ),
    output_format: str = typer.Option(
        "markdown",
        "--format",
        "-f",
        help=(
            f"Output format. One of: {', '.join(_RENDER_FORMAT_CHOICES)}. "
            "Scaffolds support markdown and html only (docx + xlsx land "
            "with the v1.x full implementations). One-pager doesn't support docx."
        ),
    ),
    competitor_id: str | None = typer.Option(
        None,
        "--competitor",
        help=(
            "For the sales-battle-card scaffold: the competitor node id to "
            "render against. Defaults to the first competitor by id."
        ),
    ),
    date_override: str | None = typer.Option(
        None,
        "--date",
        help=(
            "Pin the generation date (YYYY-MM-DD). For idempotency assertions; "
            "defaults to today."
        ),
    ),
) -> None:
    """Render a planning document from the vault.

    v0.3.0 ships full MRD (markdown/html/docx) and one-pager (markdown/html).
    v0.4.0 ships 19 scaffolded generators for PID, business plan, sales
    battle card, decision log, SRD/SRS/HRS, etc. — runnable templates with
    typed-node citations and `_scaffold_` footer flags that adopters fill in.
    """

    choices = _all_render_choices()
    if doc not in choices:
        typer.secho(
            f"error: unknown doc '{doc}'. Known: {', '.join(choices)}.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)

    if output_format not in _RENDER_FORMAT_CHOICES:
        typer.secho(
            f"error: unknown format '{output_format}'. One of: {', '.join(_RENDER_FORMAT_CHOICES)}.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)

    gen_date = None
    if date_override is not None:
        from datetime import date

        try:
            gen_date = date.fromisoformat(date_override)
        except ValueError as exc:
            typer.secho(
                f"error: --date must be YYYY-MM-DD ({exc})",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=2) from exc

    out_resolved = out.resolve() if out is not None else None

    try:
        if doc == "mrd":
            result = render_mrd(
                path.resolve(),
                output_path=out_resolved,
                generation_date=gen_date,
                write=True,
                output_format=output_format,
            )
        elif doc == "one-pager":
            if output_format == "docx":
                typer.secho(
                    "error: the one-pager doesn't ship a docx writer "
                    "(PRD §11). Use --format markdown or --format html.",
                    fg=typer.colors.RED,
                    err=True,
                )
                raise typer.Exit(code=2)
            result = render_one_pager(
                path.resolve(),
                output_path=out_resolved,
                generation_date=gen_date,
                write=True,
                output_format=output_format,
            )
        else:
            # Scaffold path.
            if output_format == "docx":
                typer.secho(
                    f"error: scaffolds don't yet ship docx output ('{doc}'). "
                    "Use --format markdown or --format html. Full docx support "
                    "lands with the v1.x full implementations.",
                    fg=typer.colors.RED,
                    err=True,
                )
                raise typer.Exit(code=2)
            options: dict[str, str] = {}
            if competitor_id is not None:
                options["competitor_id"] = competitor_id
            result = render_scaffold(
                doc,
                path.resolve(),
                output_path=out_resolved,
                generation_date=gen_date,
                write=True,
                output_format=output_format,
                options=options,
            )
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except ScaffoldProfileError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except ValueError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    assert result.output_path is not None
    size = (
        len(result.content)
        if isinstance(result.content, (bytes, bytearray))
        else len(result.content.encode("utf-8"))
    )
    typer.echo(f"Rendered {doc} ({output_format}) → {result.output_path}")
    typer.echo(f"  template:  {result.template_name}")
    typer.echo(f"  bytes:     {size}")


@app.command("viewer")
def viewer_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
    out: Path | None = typer.Option(
        None,
        "--out",
        "-o",
        help="Output path. Defaults to <vault>/vault-graph.html.",
    ),
    mode: str = typer.Option(
        "graph",
        "--mode",
        "-m",
        help=(
            f"View mode. One of: {', '.join(VIEW_MODES)}. "
            "`ifu-chain` and `predicate-tree` require the medical-device profile."
        ),
    ),
) -> None:
    """Render a D3-based interactive HTML viewer for the vault.

    Single self-contained HTML file. Opens in any browser, no server
    required. D3 loaded from CDN; the vault data is embedded as a JSON
    island so the file works offline once D3 has loaded once.

    Three view modes:

    * `graph` (default) — every node, every edge. Color by node type.
    * `ifu-chain` — only indication-for-use nodes, connected via
      preceded_by / followed_by. Medical-device profile only.
    * `predicate-tree` — only regulatory-clearance nodes, connected via
      preceded_by. Medical-device profile only.
    """

    if mode not in VIEW_MODES:
        typer.secho(
            f"error: unknown mode '{mode}'. One of: {', '.join(VIEW_MODES)}.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)

    try:
        result = render_viewer(
            path.resolve(),
            output_path=out.resolve() if out is not None else None,
            mode=mode,
            write=True,
        )
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except ViewerProfileError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    assert result.output_path is not None
    typer.echo(f"Rendered viewer ({mode}) → {result.output_path}")
    typer.echo(f"  nodes:  {result.node_count}")
    typer.echo(f"  links:  {result.link_count}")
    typer.echo(f"  bytes:  {len(result.content.encode('utf-8'))}")


@app.command("list-nodes")
def list_nodes_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory to query. Defaults to the current directory.",
    ),
    type_name: str | None = typer.Option(
        None,
        "--type",
        "-t",
        help="Filter to one node type (e.g. 'pillar', 'competitor').",
    ),
    namespace: str | None = typer.Option(
        None,
        "--namespace",
        "-n",
        help="Filter to one namespace.",
    ),
    auto_inject_only: bool = typer.Option(
        False,
        "--auto-inject-only",
        help="Only return nodes with `auto_inject: true` (the pillars set).",
    ),
    source_kind: str | None = typer.Option(
        None,
        "--source-kind",
        help="Filter source nodes by source_kind (e.g. 'fda-510k-summary').",
    ),
    current_only: bool = typer.Option(
        False,
        "--current-only",
        help="Drop nodes that are superseded, ended or not yet valid on the reference date.",
    ),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Reference date (YYYY-MM-DD) for `current`. Default: today."
    ),
) -> None:
    """List vault nodes as JSON. Used by the `query` skill for candidate selection.

    Returns one object per matching node with the frontmatter fields that
    matter for retrieval (id, title, type, namespace, summary, auto_inject,
    applicable_when, confidence, verified_at, staleness_signal, tags, plus
    relevant type-specific fields). Includes the outbound edge list and
    `current` (valid on the reference date). Sorted by id.
    """

    day = _parse_date_option(as_of, "--as-of")
    try:
        nodes = list_nodes(
            path.resolve(),
            type_name=type_name,
            namespace=namespace,
            auto_inject_only=auto_inject_only,
            source_kind=source_kind,
            current_only=current_only,
            as_of=day,
        )
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    typer.echo(to_json({"count": len(nodes), "nodes": nodes}))


@app.command("get-node")
def get_node_command(
    node_id: str = typer.Argument(
        ...,
        metavar="ID",
        help="The node id to fetch (e.g. 'pillar-icp-ambulatory-cardiac-patients').",
    ),
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory to query. Defaults to the current directory.",
    ),
) -> None:
    """Return one node's full frontmatter, body, and edges (both directions) as JSON.

    The inbound-edges view is what makes typed edge walks cheap: when an
    LLM asks 'what derives from this source?' or 'what depends on this
    decision?', the answer is one CLI call instead of a vault-wide grep.
    """

    try:
        data = get_node(path.resolve(), node_id)
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except NodeNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    typer.echo(to_json(data))


# ---------------------------------------------------------------------------
# Search and graph index (_system/cb-index.sqlite)
# ---------------------------------------------------------------------------


def _parse_date_option(value: str | None, flag: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        typer.secho(f"error: {flag} must be YYYY-MM-DD, got {value!r}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc


def _index_error_exit(exc: Exception) -> typer.Exit:
    typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
    return typer.Exit(code=2)


@app.command("index")
def index_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
) -> None:
    """Rebuild the search and graph index (`_system/cb-index.sqlite`) and print stats as JSON.

    You rarely need this: `cb search` and `cb neighbors` check the index
    against the node files on every call and rebuild it when anything
    changed. The index is derived, gitignored, and safe to delete.
    Not the same as `_system/INDEX.md` (see `cb maintain rebuild-index`).
    """

    try:
        stats = build_index(path.resolve())
    except (VaultNotFoundError, SearchIndexError) as exc:
        raise _index_error_exit(exc) from exc
    typer.echo(to_json(stats.to_dict()))


@app.command("search")
def search_command(
    query: str = typer.Argument(
        ...,
        metavar="QUERY",
        help="Natural-language query, e.g. 'why 7-day wear and not 14'.",
    ),
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory to search. Defaults to the current directory.",
    ),
    type_name: str | None = typer.Option(
        None, "--type", "-t", help="Only return nodes of this type."
    ),
    namespace: str | None = typer.Option(
        None, "--namespace", "-n", help="Only return nodes in this namespace."
    ),
    limit: int = typer.Option(10, "--limit", "-l", help="Maximum results (default 10)."),
    all_terms: bool = typer.Option(
        False,
        "--all-terms",
        help="Require every query term to match (default: any term; BM25 ranks fuller matches higher).",
    ),
    current_only: bool = typer.Option(
        False,
        "--current-only",
        help="Drop nodes that are superseded, ended or not yet valid on the reference date.",
    ),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Reference date (YYYY-MM-DD) for `current`. Default: today."
    ),
    rebuild: bool = typer.Option(
        False, "--rebuild", help="Force an index rebuild before searching."
    ),
) -> None:
    """Ranked full-text search (BM25) over node titles, summaries, tags, applicable_when and bodies.

    Prints JSON: each result has id, title, type, namespace, summary, path,
    confidence, verified_at, score (higher is more relevant) and a snippet.
    Used by the `query` skill for candidate selection; follow up with
    `cb get-node` or `cb neighbors` on the hits.
    """

    try:
        data = search(
            path.resolve(),
            query,
            type_name=type_name,
            namespace=namespace,
            limit=limit,
            all_terms=all_terms,
            as_of=_parse_date_option(as_of, "--as-of"),
            current_only=current_only,
            rebuild=rebuild,
        )
    except (VaultNotFoundError, SearchIndexError) as exc:
        raise _index_error_exit(exc) from exc
    typer.echo(to_json(data))


@app.command("neighbors")
def neighbors_command(
    node_id: str = typer.Argument(..., metavar="ID", help="The node id to start from."),
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
    depth: int = typer.Option(
        1, "--depth", "-d", help=f"Hops to walk, 1-{MAX_NEIGHBOR_DEPTH} (default 1)."
    ),
    direction: str = typer.Option(
        "both",
        "--direction",
        help="'out' (edges this node declares), 'in' (edges pointing at it), or 'both'.",
    ),
    edge_types: list[str] | None = typer.Option(
        None,
        "--edge-type",
        "-e",
        help="Only follow this edge type. Repeat for several (e.g. -e derived_from -e supports).",
    ),
    as_of: str | None = typer.Option(
        None, "--as-of", help="Reference date (YYYY-MM-DD) for `current`. Default: today."
    ),
    rebuild: bool = typer.Option(
        False, "--rebuild", help="Force an index rebuild before walking."
    ),
) -> None:
    """Walk typed edges from one node, several hops out, and print the reached nodes as JSON.

    Each reached node appears once, at its shortest distance, with the edge
    that reached it (`via`). Edges pointing at ids that don't exist are
    listed under `dangling_edges`. Answers questions like "everything that
    derives from this source within two hops" in one call.
    """

    try:
        data = neighbors(
            path.resolve(),
            node_id,
            depth=depth,
            direction=direction,
            edge_types=edge_types or None,
            as_of=_parse_date_option(as_of, "--as-of"),
            rebuild=rebuild,
        )
    except (VaultNotFoundError, SearchIndexError, ValueError) as exc:
        raise _index_error_exit(exc) from exc
    typer.echo(to_json(data))


# ---------------------------------------------------------------------------
# Document-driven intake helpers (v0.7.0)
# ---------------------------------------------------------------------------


@app.command("describe-doc-questions")
def describe_doc_questions_command(
    doc: str = typer.Argument(
        ...,
        metavar="DOC",
        help=(
            "Document name. Run `cb describe-doc-questions --help` and see "
            "the manifest registry — v0.7.0 ships 'mrd'; more arrive as "
            "adopter demand surfaces."
        ),
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-P",
        help=(
            "Optional vault path. When provided, the active profile is read "
            "from `_system/PROFILE.md` and sections gated by a different "
            "profile are dropped from the output."
        ),
    ),
) -> None:
    """Emit the question manifest for a document as JSON.

    Consumed by the `intake for-doc` sub-mode: the LLM reads the manifest to
    learn which sections to walk, what questions to ask, and what node types
    each section's answers should produce.

    Without `--path`, the full manifest is emitted (every section, including
    profile-gated ones). With `--path`, sections whose `profile_required`
    doesn't match the vault's profile are dropped.
    """

    try:
        manifest = load_manifest(doc)
    except UnknownDocError as exc:
        known = list_manifests()
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        if known:
            typer.secho(
                f"hint: known docs are {', '.join(known)}",
                fg=typer.colors.YELLOW,
                err=True,
            )
        raise typer.Exit(code=2) from exc
    except ManifestError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    if path is not None:
        try:
            vault = load_vault(path.resolve())
        except VaultNotFoundError as exc:
            typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc
        manifest = filter_for_profile(manifest, vault.profile_name)

    typer.echo(to_json(manifest_to_dict(manifest)))


@app.command("gaps-for-doc")
def gaps_for_doc_command(
    doc: str = typer.Argument(
        ...,
        metavar="DOC",
        help="Document name (e.g. 'mrd').",
    ),
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory to analyze. Defaults to the current directory.",
    ),
) -> None:
    """Emit a per-section gap report for a document as JSON.

    The report classifies every section of the document's question manifest
    as `complete` (every `feeds_from` slot is at or above its `min`),
    `partial` (some slots have nodes but not all are satisfied), or `empty`
    (no slot has any matching node). Sections gated by a different profile
    are dropped before analysis.

    Used by `intake for-doc` to skip complete sections, confirm partial
    ones, and pose questions on empty ones.
    """

    try:
        manifest = load_manifest(doc)
    except UnknownDocError as exc:
        known = list_manifests()
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        if known:
            typer.secho(
                f"hint: known docs are {', '.join(known)}",
                fg=typer.colors.YELLOW,
                err=True,
            )
        raise typer.Exit(code=2) from exc
    except ManifestError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    try:
        vault = load_vault(path.resolve())
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    manifest = filter_for_profile(manifest, vault.profile_name)
    # Count only current nodes: renders leave superseded and ended ones out,
    # so a section they alone would fill is a gap.
    gaps = compute_gaps(manifest, current_view(vault))
    typer.echo(to_json(gaps_to_dict(gaps)))


maintain_app = typer.Typer(
    name="maintain",
    help=(
        "Vault maintenance: auto-repair, confidence decay, INDEX.md "
        "regeneration, audit. Read+write companion to `cb validate`."
    ),
    no_args_is_help=True,
    add_completion=False,
)
app.add_typer(maintain_app, name="maintain")


@maintain_app.command("repair")
def maintain_repair_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show what would change without writing anything.",
    ),
) -> None:
    """Auto-fix what can be fixed without ambiguity.

    Repairs filename-id mismatch (renames the file to match its id),
    missing inverse edges (auto-fills `followed_by` when `preceded_by`
    points the other way), and missing `controlled_document: false` on
    risk/IFU nodes. Regenerates `_system/INDEX.md`. Idempotent.

    Errors that need human input (unknown types, duplicate ids, broken
    edge targets, missing required fields) are left alone — run
    `cb validate` to see them.
    """

    try:
        result = maintain_repair(path.resolve(), dry_run=dry_run)
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    prefix = "(dry-run) " if dry_run else ""
    typer.echo(f"{prefix}{len(result.actions)} repair action(s).")
    for action in result.actions:
        typer.echo(
            f"  {action.code}  {action.node_id}  ({action.path}): {action.detail}"
        )
    if result.index_rebuilt:
        typer.echo(f"{prefix}INDEX.md regenerated.")
    if result.readme_status == "rebuilt":
        typer.echo(f"{prefix}README auto-section refreshed.")
    elif result.readme_status == "no-markers":
        typer.secho(
            f"{prefix}README auto-section: skipped (cb:auto markers not present; "
            "run `cb scaffold --force` to add them).",
            fg=typer.colors.YELLOW,
        )


@maintain_app.command("decay")
def maintain_decay_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
    today: str | None = typer.Option(
        None,
        "--today",
        help=(
            "Pin the reference date (YYYY-MM-DD) for decay computation. "
            "Defaults to the system date."
        ),
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show what would change without writing anything.",
    ),
) -> None:
    """Apply confidence decay to fact snapshots linked to volatile metrics.

    Fact nodes with a `metric_id` get their confidence reduced based on
    age and the metric's `volatility_class`. Half-life by class:
    low = 24mo, medium = 6mo, high = 1mo. The original confidence is
    preserved as `confidence_original` so re-runs are idempotent.
    """

    today_date = None
    if today is not None:
        try:
            today_date = date.fromisoformat(today)
        except ValueError as exc:
            typer.secho(
                f"error: --today must be YYYY-MM-DD ({exc})",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=2) from exc

    try:
        result = maintain_decay(path.resolve(), today=today_date, dry_run=dry_run)
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    prefix = "(dry-run) " if dry_run else ""
    typer.echo(f"{prefix}{len(result.actions)} decay update(s).")
    for action in result.actions:
        typer.echo(
            f"  {action.node_id}  metric={action.metric_id} "
            f"({action.volatility_class}, age={action.age_months}mo): "
            f"{action.confidence_before:.2f} → {action.confidence_after:.2f}"
        )


@maintain_app.command("audit")
def maintain_audit_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
    as_json: bool = typer.Option(
        False, "--json", help="Print the report as JSON (for skills and agents)."
    ),
    today: str | None = typer.Option(
        None, "--today", help="Reference date (YYYY-MM-DD) for review-due and decay. Default: today."
    ),
    stale_after_months: float = typer.Option(
        6.0,
        "--stale-after-months",
        help="List nodes not verified within this many months as review-due (default 6).",
    ),
    max_items: int = typer.Option(
        25, "--max-items", help="Text output: nodes listed per finding before '…and N more'."
    ),
) -> None:
    """Read-only health summary: repair and decay candidates, plus lint findings.

    Lint findings: isolated nodes, sources nothing derives from, claims with
    no derived_from, body mentions of node ids that don't exist or have no
    edge, explicit contradictions, and nodes due for review.
    """

    try:
        today_date = date.fromisoformat(today) if today else None
    except ValueError as exc:
        typer.secho(f"error: --today must be YYYY-MM-DD, got {today!r}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    try:
        report = maintain_audit(
            path.resolve(), today=today_date, stale_after_months=stale_after_months
        )
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    if as_json:
        typer.echo(
            to_json(
                {
                    "repair_candidates": [
                        {"code": a.code, "node_id": a.node_id, "detail": a.detail}
                        for a in report.repair_candidates
                    ],
                    "decay_candidates": [
                        {
                            "node_id": a.node_id,
                            "volatility_class": a.volatility_class,
                            "age_months": a.age_months,
                            "confidence_before": a.confidence_before,
                            "confidence_after": a.confidence_after,
                        }
                        for a in report.decay_candidates
                    ],
                    "findings": [f.to_dict() for f in report.findings],
                }
            )
        )
        return

    typer.echo(f"Repair candidates: {len(report.repair_candidates)}")
    for action in report.repair_candidates:
        typer.echo(f"  {action.code}  {action.node_id}: {action.detail}")
    typer.echo("")
    typer.echo(f"Decay candidates: {len(report.decay_candidates)}")
    for action in report.decay_candidates:
        typer.echo(
            f"  {action.node_id}  ({action.volatility_class}, "
            f"age={action.age_months}mo): "
            f"{action.confidence_before:.2f} → {action.confidence_after:.2f}"
        )
    typer.echo("")
    typer.echo("Findings:")
    for finding in report.findings:
        color = (
            typer.colors.CYAN if finding.severity == "info" else typer.colors.YELLOW
        )
        typer.secho(f"  [{finding.severity}] {finding.code}: {finding.message}", fg=color)
        for item in finding.items[:max_items]:
            typer.echo(f"      {item}")
        hidden = len(finding.items) - max_items
        if hidden > 0:
            typer.echo(f"      …and {hidden} more (--max-items or --json for all)")


@maintain_app.command("rebuild-index")
def maintain_rebuild_index_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
) -> None:
    """Regenerate `<vault>/_system/INDEX.md` from the current nodes."""

    try:
        target = maintain_rebuild_index(path.resolve())
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(f"Regenerated {target}")


@maintain_app.command("init-readme-markers")
def maintain_init_readme_markers_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
    position: str = typer.Option(
        "after-first-h2",
        "--position",
        help=(
            "Where to insert the marker block. One of: "
            "after-first-h2 (default; matches the scaffold template), "
            "before-first-h2, end."
        ),
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show what would change without writing anything.",
    ),
) -> None:
    """Inject `<!-- cb:auto START -->` / `<!-- cb:auto END -->` markers into an
    existing vault README in place, without overwriting hand edits.

    Use this when upgrading a vault scaffolded before the comprehensive
    README landed. After this command lands the markers, run
    `cb maintain rebuild-readme` to populate the auto-section.

    Errors clearly if the README is missing or the markers are already
    present (no-op).
    """

    try:
        result = maintain_init_readme_markers(
            path.resolve(), position=position, dry_run=dry_run
        )
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except (FileNotFoundError, ValueError) as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    prefix = "(dry-run) " if dry_run else ""
    typer.echo(f"{prefix}{result.status}: {result.detail}")
    if not dry_run and result.status == "rebuilt":
        typer.echo("")
        typer.echo("Next: run `cb maintain rebuild-readme` to populate the auto-section.")


@maintain_app.command("init-gitignore-markers")
def maintain_init_gitignore_markers_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show what would change without writing anything.",
    ),
) -> None:
    """Wrap an existing vault `.gitignore` in cb:gitignore-managed markers.

    The migration path for vaults scaffolded before the marker convention
    landed. Once the markers exist, future `cb scaffold --force` runs
    splice the managed block in place without clobbering user-added
    rules (e.g. `node_modules/`, `*.mp4`).

    Errors clearly if the `.gitignore` is missing or already has markers.
    """

    try:
        result = maintain_init_gitignore_markers(path.resolve(), dry_run=dry_run)
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except (FileNotFoundError, ValueError) as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    prefix = "(dry-run) " if dry_run else ""
    typer.echo(f"{prefix}{result.status}: {result.detail}")
    if not dry_run and result.status == "rebuilt":
        typer.echo("")
        typer.echo(
            "Future `cb scaffold --force` runs will splice the managed "
            "block in place — user rules outside the markers are preserved."
        )


@maintain_app.command("rebuild-readme")
def maintain_rebuild_readme_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault directory. Defaults to the current directory.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show what would change without writing anything.",
    ),
) -> None:
    """Regenerate the auto-section of `<vault>/README.md`.

    The auto-section lives between `<!-- cb:auto START -->` and
    `<!-- cb:auto END -->` markers. Everything outside the markers is
    preserved. Errors clearly if the README is missing or has no markers
    — run `cb scaffold --force` to regenerate the README from the
    current scaffold template (overwrites hand edits).

    `cb maintain repair` already calls this silently when the markers
    are present; use this command for an explicit refresh or when
    diagnosing why the auto-section didn't update.
    """

    try:
        result = maintain_rebuild_readme(path.resolve(), strict=True, dry_run=dry_run)
    except VaultNotFoundError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except (FileNotFoundError, ValueError) as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    prefix = "(dry-run) " if dry_run else ""
    if result.status == "rebuilt":
        typer.echo(f"{prefix}Regenerated auto-section in {result.path}")
    else:
        typer.echo(f"{prefix}{result.status}: {result.detail}")


log_app = typer.Typer(
    name="log",
    help="The vault log (_system/LOG.md): an append-only record of what happened and when.",
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
app.add_typer(log_app, name="log")


@log_app.command("add")
def log_add_command(
    kind: str = typer.Option(
        ...,
        "--kind",
        "-k",
        help=f"Entry kind, e.g. {', '.join(KNOWN_LOG_KINDS)}.",
    ),
    title: str = typer.Option(..., "--title", "-t", help="One-line title."),
    nodes: list[str] | None = typer.Option(
        None, "--node", "-N", help="A node id this entry touched. Repeat for several."
    ),
    note: str | None = typer.Option(None, "--note", help="Optional free-text detail."),
    path: Path = typer.Option(
        Path("."), "--path", "-P", help="Vault directory. Defaults to the current directory."
    ),
    entry_date: str | None = typer.Option(
        None, "--date", help="Entry date (YYYY-MM-DD). Default: today."
    ),
) -> None:
    """Append an entry to `_system/LOG.md`. Never rewrites earlier entries."""

    vault = path.resolve()
    if not (vault / "_system" / "PROFILE.md").is_file():
        typer.secho(
            f"error: {vault} does not look like a company-brain vault (missing _system/PROFILE.md)",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)
    try:
        day = date.fromisoformat(entry_date) if entry_date else None
        entry = append_log_entry(vault, kind, title, nodes=nodes, note=note, today=day)
    except ValueError as exc:  # LogError subclasses ValueError, as does a bad --date
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(f"Logged: [{entry.date}] {entry.kind} | {entry.title}")


@log_app.command("show")
def log_show_command(
    path: Path = typer.Option(
        Path("."), "--path", "-P", help="Vault directory. Defaults to the current directory."
    ),
    limit: int = typer.Option(10, "--limit", "-l", help="Newest N entries (default 10)."),
    kind: str | None = typer.Option(None, "--kind", "-k", help="Only entries of this kind."),
    as_json: bool = typer.Option(False, "--json", help="Print entries as JSON."),
) -> None:
    """Show the most recent log entries, oldest of them first."""

    entries = read_log_entries(path.resolve(), limit=limit, kind=kind)
    if as_json:
        typer.echo(to_json({"count": len(entries), "entries": [e.to_dict() for e in entries]}))
        return
    if not entries:
        typer.echo("No log entries.")
        return
    for entry in entries:
        typer.echo(f"[{entry.date}] {entry.kind} | {entry.title}")
        if entry.nodes:
            typer.echo(f"    nodes: {', '.join(entry.nodes)}")


mcp_app = typer.Typer(
    name="mcp",
    help="Serve a vault to MCP clients (Claude Desktop, Claude Code, Cursor, ...).",
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
app.add_typer(mcp_app, name="mcp")


@mcp_app.command("serve")
def mcp_serve_command(
    path: Path = typer.Option(
        Path("."),
        "--path",
        "-P",
        help="Vault to serve. Defaults to the current directory. Use an absolute path in client configs.",
    ),
) -> None:
    """Run a read-only MCP server for one vault over stdio.

    Tools: search, get_node, neighbors, list_nodes, describe_profile. The
    vault is fixed at startup; no tool takes a path or writes to the vault.
    Register it with a client, e.g. for Claude Code:

        claude mcp add company-brain -- cb mcp serve --path /abs/path/to/vault
    """

    vault = path.resolve()
    if not (vault / "_system" / "PROFILE.md").is_file():
        typer.secho(
            f"error: {vault} does not look like a company-brain vault (missing _system/PROFILE.md)",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)
    mcp_serve(vault)


@app.command("install-skills")
def install_skills_command(
    source: Path = typer.Option(
        Path("."),
        "--source",
        "-s",
        help=(
            "Path to the company-brain repo (must contain a skills/ directory). "
            "Defaults to the current directory."
        ),
    ),
    target: Path = typer.Option(
        Path.home() / ".claude" / "skills",
        "--target",
        "-t",
        help="Directory where Claude Code looks for skills. Default: ~/.claude/skills/.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help=(
            "Replace any existing file or symlink at target paths. Without --force, "
            "conflicts are reported and skipped."
        ),
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show what would happen without making any filesystem changes.",
    ),
) -> None:
    """Symlink the company-brain skills into Claude Code's skill directory.

    Run once after ``uv tool install`` so Claude Code can find the seven skills
    shipped with company-brain (``vault-architect``, ``intake``, ``atomize``,
    ``query``, ``doc-generate``, ``maintain``, ``visualize``).

    Re-running is safe: symlinks already pointing at the right source are
    reported as ``skipped``. Conflicts with existing files or links pointing
    elsewhere are reported and skipped unless ``--force`` is passed.
    """

    try:
        result = install_skills_fn(source, target, force=force, dry_run=dry_run)
    except SkillSourceError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    if dry_run:
        typer.secho("(dry-run; no changes will be made)", fg=typer.colors.CYAN)
    typer.echo(f"source: {result.source}")
    typer.echo(f"target: {result.target}")
    if result.target_created:
        typer.echo(f"  {'would create' if dry_run else 'created'} target directory")
    typer.echo("")

    for action in result.actions:
        if action.status == "installed":
            typer.secho(f"  installed   {action.name}", fg=typer.colors.GREEN)
        elif action.status == "replaced":
            typer.secho(f"  replaced    {action.name}", fg=typer.colors.GREEN)
        elif action.status == "planned":
            typer.secho(f"  would link  {action.name}  ({action.detail})", fg=typer.colors.CYAN)
        elif action.status == "skipped":
            typer.echo(f"  skipped     {action.name}  ({action.detail})")
        elif action.status == "conflict":
            typer.secho(
                f"  conflict    {action.name}  ({action.detail})",
                fg=typer.colors.YELLOW,
            )

    if result.conflicts:
        typer.echo("")
        typer.secho(
            f"{len(result.conflicts)} conflict(s). Re-run with --force to replace, "
            "or remove the existing entries manually.",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(code=1)


def main() -> None:
    """Entry point declared in pyproject.toml as `cb`."""
    app()


if __name__ == "__main__":
    main()
