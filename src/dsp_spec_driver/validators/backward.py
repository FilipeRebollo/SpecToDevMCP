"""Backward coverage: everything in the design has an origin in the FSD or in an approved decision."""

from __future__ import annotations

from .. import models as m
from ..models import Finding
from ..state import State, same_name
from .forward import references

# Requirement types that can justify each kind of element.
JUSTIFIED_BY: dict[str, set[str]] = {
    "column": {"field"},
    "filter": {"filter", "rule", "security"},
    "calculation": {"rule", "field"},
    "association": {"field", "rule"},
    "parameter": {"filter", "rule", "nonfunctional"},
    "setting": {"security", "nonfunctional"},
    "object": {"source", "security", "nonfunctional"},
    "grain": {"grain"},
    "aggregation": {"grain", "rule", "field"},
    "technical": {"field", "rule", "grain", "filter", "source"},
}


def check_object(state: State, obj: m.DesignObjectIn) -> list[Finding]:
    out: list[Finding] = []

    def fail(rule: str, item: str, reason: str, action: str, warning: bool = False) -> None:
        out.append(Finding(rule=rule, severity="warning" if warning else "error", item=f"{obj.name}.{item}", reason=reason, next_action=action))  # fmt: skip

    for kind, name, refs in references(obj):
        for ref in refs:
            if ref not in state.requirements and ref not in state.decisions:
                fail("backward.unknown_reference", name, f"'{ref}' does not exist.", "Use an existing requirement or decision ID.")
        types = {state.requirements[r].type for r in refs if r in state.requirements}
        wrong = types - JUSTIFIED_BY[kind]
        if wrong and not types & JUSTIFIED_BY[kind]:
            fail("backward.wrong_reference", name, f"A requirement of type {sorted(wrong)} cannot justify a {kind}.",
                 f"Map it to a requirement of type {sorted(JUSTIFIED_BY[kind])}.")  # fmt: skip
        justified = bool(types & JUSTIFIED_BY[kind]) or f"{kind}:{obj.name}.{name}" in state.allowed

        needs_origin = kind in {"column", "filter", "calculation", "association", "parameter"}
        if kind == "setting":
            needs_origin = obj.persisted if name == "persisted" else bool(obj.data_access_control)
        if needs_origin and not justified:
            what = {
                "column": f"Column '{name}' is exposed, but no FSD field or approved decision asks for it.",
                "association": f"Association '{name}' brings in attributes or texts that nothing in the FSD asks for.",
            }.get(kind, f"The {kind} '{name}' has no origin in the FSD or an approved decision.")
            fail(f"backward.unmapped_{kind}", name, what,
                 "Remove it, or map it to the requirement that asks for it. If you think it is needed, save a question.")  # fmt: skip

    seen: dict[str, str] = {}
    for c in obj.columns:
        if c.role == "technical" and c.exposed:
            fail("backward.technical_exposed", c.name, "A technical column is exposed.", "Set exposed to false.")
        if c.role != "technical" and not c.exposed:
            fail("backward.hidden_column", c.name, "Only technical columns can be hidden.", "Set role to 'technical' or remove it.")
        if not c.exposed:
            continue
        for ref in c.mapped_to:
            r = state.requirements.get(ref)
            if not r or r.type != "field":
                continue
            if ref in seen:
                fail("backward.duplicate_mapping", c.name, f"{ref} already justifies column '{seen[ref]}'. One field justifies one column.",
                     "Remove the extra column. A label or text needs its own field in the FSD.")  # fmt: skip
            seen[ref] = c.name
            if not same_name(r.field_name, c.name) and not same_name(r.field_name, c.business_name):
                fail("backward.name_differs", c.name, f"{ref} asks for '{r.field_name}'.",
                     "Check that this is the same field. Use the FSD name as the business name.", True)  # fmt: skip
    return out


def check(state: State) -> list[Finding]:
    out = [f for obj in state.designs.values() for f in check_object(state, obj)]
    for obj in state.designs.values():
        changed = [ref for ref, value in obj.based_on.items() if state.ref_hash(ref) != value]
        if changed:
            out.append(Finding(rule="backward.stale_design", item=obj.name, reason=f"Changed since this object was designed: {', '.join(changed)}.",
                               next_action="Review the object against the new text and save it again."))  # fmt: skip
    return out
