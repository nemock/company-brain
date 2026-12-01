"""When a node holds: validity windows and supersession.

Two optional frontmatter fields and one edge pair let the vault record that
knowledge changes without overwriting it:

* ``valid_from`` / ``valid_until`` — when the claim held in the world.
  ``valid_until`` is exclusive. ``verified_at`` stays what it was: when
  someone last checked the node, which is a different clock.
* ``supersedes`` / ``superseded_by`` edges — a newer node replaces an older
  one. The older node stays in the vault as history.

A node is **valid on date D** when all three hold:

1. it has no ``valid_from``, or ``valid_from <= D``;
2. it has no ``valid_until``, or ``valid_until > D``;
3. no node supersedes it with effect on or before D. A supersession takes
   effect at the superseding node's ``valid_from``, or immediately if that
   node has none.

"Current" means valid today. The search index applies the same rule in SQL
(:mod:`company_brain.index`); keep the two in step.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from .vault import Node, Vault

SUPERSEDES = "supersedes"
SUPERSEDED_BY = "superseded_by"


def coerce_date(value: Any) -> date | None:
    """A YAML date, datetime, or ISO string as a ``date``; anything else is None."""

    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


@dataclass
class Supersession:
    successor: str
    effective: date | None  # the successor's valid_from; None = immediately


@dataclass
class TemporalStatus:
    valid: bool
    as_of: date
    reason: str | None = None  # "not-yet-valid" | "ended" | "superseded"
    valid_from: date | None = None
    valid_until: date | None = None
    superseded_by: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "current": self.valid,
            "as_of": self.as_of.isoformat(),
            "reason": self.reason,
            "valid_from": self.valid_from.isoformat() if self.valid_from else None,
            "valid_until": self.valid_until.isoformat() if self.valid_until else None,
            "superseded_by": self.superseded_by,
        }


def supersessions(vault: Vault) -> dict[str, list[Supersession]]:
    """Map each superseded node id to the nodes that replace it.

    Reads both directions (``A supersedes B`` and ``B superseded_by A``) so
    the answer is right even before ``cb maintain repair`` has filled in the
    inverse edge. Successor ids that don't resolve are ignored here; the
    validator reports them.
    """

    by_id = vault.nodes_by_id
    pairs: set[tuple[str, str]] = set()  # (old, new)
    for node in vault.nodes:
        for edge in node.edges:
            if edge.type == SUPERSEDES:
                pairs.add((edge.target, node.id))
            elif edge.type == SUPERSEDED_BY:
                pairs.add((node.id, edge.target))

    out: dict[str, list[Supersession]] = {}
    for old, new in sorted(pairs):
        successor = by_id.get(new)
        if successor is None or old not in by_id:
            continue
        out.setdefault(old, []).append(
            Supersession(new, coerce_date(successor.frontmatter.get("valid_from")))
        )
    return out


def status(
    node: Node,
    as_of: date,
    succession: dict[str, list[Supersession]],
) -> TemporalStatus:
    """Whether ``node`` is valid on ``as_of``, and why not if it isn't."""

    valid_from = coerce_date(node.frontmatter.get("valid_from"))
    valid_until = coerce_date(node.frontmatter.get("valid_until"))
    replaced = [s for s in succession.get(node.id, []) if s.effective is None or s.effective <= as_of]
    result = TemporalStatus(
        valid=True,
        as_of=as_of,
        valid_from=valid_from,
        valid_until=valid_until,
        superseded_by=[s.successor for s in succession.get(node.id, [])],
    )
    if valid_from is not None and valid_from > as_of:
        result.valid, result.reason = False, "not-yet-valid"
    elif valid_until is not None and valid_until <= as_of:
        result.valid, result.reason = False, "ended"
    elif replaced:
        result.valid, result.reason = False, "superseded"
    return result


def current_view(vault: Vault, as_of: date | None = None) -> Vault:
    """A copy of ``vault`` holding only the nodes valid on ``as_of`` (default
    today). Edges into dropped nodes are left in place; generators already
    treat unresolved targets as absent."""

    day = as_of or date.today()
    succession = supersessions(vault)
    kept = [n for n in vault.nodes if status(n, day, succession).valid]
    return Vault(path=vault.path, profile_name=vault.profile_name, nodes=kept)
