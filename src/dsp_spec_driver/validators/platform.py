"""Datasphere rules on persistence, semantic usage, associations and analytic models."""

from __future__ import annotations

from ..models import Finding
from ..state import State


def _protected_below(state: State, name: str, seen: frozenset[str] = frozenset()) -> str | None:
    for info in state.analyses[name].sources.values():
        child = state.designs.get(info.name)
        if child and child.name not in seen:
            if child.data_access_control:
                return child.name
            if found := _protected_below(state, child.name, seen | {name}):
                return found
    return None


def check(state: State) -> list[Finding]:
    out: list[Finding] = []

    def fail(rule: str, item: str, reason: str, action: str) -> None:
        out.append(Finding(rule=rule, item=item, reason=reason, next_action=action))

    known = state.sources_for()
    for name, obj in state.designs.items():
        if obj.persisted:
            if protected := _protected_below(state, name):
                fail("platform.persist_protected", name, f"It reads from {protected}, which has a data access control, so it cannot be persisted.",
                     "Move the data access control to this view, or persist the views below.")  # fmt: skip
            if len(obj.parameters) > 1 or any(p.default is None for p in obj.parameters):
                fail("platform.persist_parameters", name, "A persisted view can have one parameter at most, with a default value.",
                     "Reduce the parameters or do not persist it.")  # fmt: skip
        roles = {c.role for c in obj.columns}
        if obj.semantic_usage == "fact" and "measure" not in roles:
            fail("platform.fact_measure", name, "A fact needs at least one measure.", "Add the measure or change the semantic usage.")
        if (obj.type == "analytic_model") != (obj.semantic_usage == "analytic_model"):
            fail("platform.semantic_usage", name, "Type and semantic usage do not fit together.",
                 "Use 'analytic_model' for both, or for neither.")  # fmt: skip
        if obj.type == "analytic_model":
            for info in state.analyses[name].sources.values():
                if info.semantic_usage not in {"fact", "analytic_model", None}:
                    fail("platform.analytic_model_source", name, f"{info.name} is a {info.semantic_usage}. The source must be a fact.",
                         "Use a fact or another analytic model as the source.")  # fmt: skip
        names = {c.name for c in obj.columns}
        for a in obj.associations:
            item = f"{name}.{a.name}"
            if bad := [p.left for p in a.on if p.left not in names]:
                fail("platform.association_column", item, f"Not in the output: {', '.join(bad)}.", "Add the column to the output.")
            target = known.get(a.target)
            if not target:
                fail("platform.association_target", item, f"Target '{a.target}' is not recorded.",
                     "Look it up and call record_discovery, or save its design first.")  # fmt: skip
                continue
            keys = {c.name for c in target.columns if c.key}
            mapped = {p.right for p in a.on}
            if a.kind == "dimension" and keys - mapped:
                fail("platform.association_keys", item, f"Key column(s) of {a.target} are not mapped: {', '.join(sorted(keys - mapped))}.",
                     "Map every key of the target.")  # fmt: skip
    return out



