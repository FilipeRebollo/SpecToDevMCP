"""Forward coverage: every FSD item, field and rule reaches a requirement, a design element and a test."""

from __future__ import annotations

from .. import models as m
from ..documents import normalize
from ..models import Finding
from ..state import State


def requirement_problem(state: State, r: m.RequirementIn) -> tuple[str, str] | None:
    """Why a requirement has no valid origin, or None. Also used when the agent saves one."""
    if bool(r.item_id) == bool(r.decision_id):
        return "It needs exactly one origin: an FSD item with a quote, or an approved decision.", "Set item_id and quote."
    if r.decision_id:
        if not state.decision_approved(r.decision_id):
            return f"Decision '{r.decision_id}' does not exist or is not approved.", "Request approval of the decision first."
    else:
        item = state.fsd_items.get(r.item_id or "")
        if not item:
            return f"FSD item '{r.item_id}' does not exist.", "Use an existing item, or remove the requirement if the FSD dropped it."
        quote = normalize(r.quote or "")
        if len(quote) < 3 or quote.lower() not in item.text.lower():
            return (
                f"The quote does not appear in FSD item {item.id}.",
                "Quote the item word for word. If the FSD does not say it, do not add it; save a question instead.",
            )
    missing = {"field": not r.field_name, "source": not r.entity, "grain": not r.grain_keys}.get(r.type, False)
    if missing:
        wanted = {"field": "field_name", "source": "entity", "grain": "grain_keys"}[r.type]
        return f"A requirement of type '{r.type}' needs {wanted}.", f"Set {wanted}."
    return None


def check_requirements(state: State) -> list[Finding]:
    out = []
    by_section: dict[str, list[str]] = {}
    for item in state.open_items:
        by_section.setdefault(item.section_id, []).append(item.id)
    for section, ids in by_section.items():
        out.append(Finding(rule="forward.open_item", item=section,
                           reason=f"{len(ids)} FSD item(s) have no requirement and no reason to skip them: {', '.join(ids[:12])}.",
                           next_action="Read them with get_items, then save requirements or dismiss them with a reason."))  # fmt: skip
    for r in state.requirements.values():
        if problem := requirement_problem(state, r):
            out.append(Finding(rule="forward.origin", item=r.id, reason=problem[0], next_action=problem[1]))
        elif r.based_on != state.ref_hash(r.item_id or r.decision_id or ""):
            out.append(Finding(rule="forward.stale_requirement", item=r.id, reason="Its FSD item or decision has changed.",
                               next_action="Read the item again and save the requirement with the same ID."))  # fmt: skip
    present = {r.type for r in state.requirements.values()}
    for kind in ("field", "grain", "source"):
        if kind not in present:
            out.append(Finding(rule="forward.missing_type", item=kind, reason=f"There is no requirement of type '{kind}'.",
                               next_action="Find it in the FSD, or save a blocking question if the FSD does not say."))  # fmt: skip
    for q in state.questions.values():
        if q.blocking and q.answer is None:
            out.append(Finding(rule="forward.open_question", item=q.id, reason="A blocking question has no answer.",
                               next_action=f"Call request_approval with subject 'question' and id '{q.id}'."))  # fmt: skip
    return out


def references(obj: m.DesignObjectIn) -> list[tuple[str, str, list[str]]]:
    """(kind of element, element name, IDs that justify it) for every traceable element of an object."""
    out: list[tuple[str, str, list[str]]] = [("grain", "grain", obj.grain_mapped_to)]
    for node in obj.nodes:
        if isinstance(node, m.FilterNode):
            out.append(("filter", node.name, node.mapped_to))
        elif isinstance(node, m.CalculatedNode):
            out += [("calculation", c.name, c.mapped_to) for c in node.columns]
        elif isinstance(node, m.AggregationNode):
            out.append(("filter" if node.having else "aggregation", node.name, node.mapped_to))
    out += [("column" if c.exposed else "technical", c.name, c.mapped_to) for c in obj.columns]
    out += [("association", a.name, a.mapped_to) for a in obj.associations]
    out += [("parameter", p.name, p.mapped_to) for p in obj.parameters]
    out += [
        ("setting", "persisted", obj.persisted_mapped_to),
        ("setting", "data_access_control", obj.access_control_mapped_to),
        ("object", "object", obj.other_requirements),
    ]
    return out


# Which kinds of element can satisfy a requirement type.
SATISFIED_BY: dict[str, set[str]] = {
    "field": {"column"},
    "rule": {"calculation", "filter", "aggregation", "column", "association", "parameter"},
    "filter": {"filter", "parameter"},
    "grain": {"grain"},
    "source": {"object"},
    "security": {"setting", "filter", "object"},
    "nonfunctional": {"setting", "object", "parameter"},
}


def check_design(state: State) -> list[Finding]:
    out = []
    final = {d.name for d in state.final_objects}
    elements = [(d.name, *ref) for d in state.designs.values() for ref in references(d)]
    read = {n.object for d in state.designs.values() for n in d.nodes if isinstance(n, m.SourceNode)}
    for r in state.requirements.values():
        met = [e for e in elements if r.id in e[3] and e[1] in SATISFIED_BY[r.type]]
        if r.type == "source" and not met:
            found = {o.name for d in state.discoveries.values() if r.id in d.requirement_ids for o in d.objects if o.verdict == "reuse"}
            if found & read:
                continue
        if not met:
            label = r.field_name or r.entity or r.statement
            out.append(Finding(rule="forward.not_designed", item=r.id, reason=f"{r.type.capitalize()} '{label}' is in no design object.",
                               next_action=f"Add it to a design object and map it to {r.id}."))  # fmt: skip
        elif r.type == "field" and not any(e[0] in final for e in met):
            out.append(Finding(rule="forward.field_lost", item=r.id,
                               reason=f"Field '{r.field_name}' exists in {met[0][0]} but not in the final object ({', '.join(sorted(final))}).",
                               next_action="Carry the field through to the final object."))  # fmt: skip
    for d in state.decisions.values():
        if not state.decision_approved(d.id):
            out.append(Finding(rule="forward.open_decision", item=d.id, reason="The decision is not approved.",
                               next_action=f"Call request_approval with subject 'decision' and id '{d.id}'."))  # fmt: skip
    for q in state.questions.values():
        if q.blocking and q.answer is None:
            out.append(Finding(rule="forward.open_question", item=q.id, reason="A blocking question has no answer.",
                               next_action=f"Call request_approval with subject 'question' and id '{q.id}'."))  # fmt: skip
    return out


def test_is_stale(state: State, test: m.Test) -> bool:
    return any(value != current_hash(state, key) for key, value in test.based_on.items())


def current_hash(state: State, key: str) -> str:
    from ..store import digest

    if key in state.designs:
        return digest(state.designs[key])
    return state.ref_hash(key)


def untested(state: State) -> list[m.Requirement]:
    passed = {
        r for t in state.tests.values()
        if t.result and t.result.status == "pass" and not test_is_stale(state, t) for r in t.requirement_ids
    }  # fmt: skip
    return [r for r in state.requirements.values() if r.id not in passed and not state.waived(r.id)]


def check_tests(state: State) -> list[Finding]:
    out = []
    for t in state.tests.values():
        if t.result and t.result.status == "fail":
            out.append(Finding(rule="forward.failed_test", item=t.id, reason=f"Expected {t.expected!r}, got {t.result.actual!r}.",
                               next_action="Fix the object, record the build again and repeat the test."))  # fmt: skip
        elif test_is_stale(state, t):
            out.append(Finding(rule="forward.stale_test", item=t.id, reason="The requirement or the design changed after this test.",
                               next_action="Repeat the test and save the new result with the same ID."))  # fmt: skip
    for r in untested(state):
        out.append(Finding(rule="forward.not_tested", item=r.id, reason="No passing test and no approved waiver.",
                           next_action="Save a test with its result, or request a waiver with a reason."))  # fmt: skip
    return out
