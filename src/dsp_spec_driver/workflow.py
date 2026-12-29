"""Phases, gates and the next action."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from . import approvals
from . import models as m
from .config import load_config
from .documents import find_candidates
from .models import Finding, Phase
from .state import State
from .store import Store, digest
from .validators import forward, reuse, run_design

MAX_ITEMS = 15
# One batch of FSD items. Table rows are quick to handle, because one field table covers many of them.
BATCH_ROWS, BATCH_TEXTS, BATCH_CHARACTERS = 100, 30, 14_000
LONG_CHAT = 60_000  # estimated tokens of tool calls in one chat
NEW_CHAT = "Suggest that the user starts a new chat for the next step. Everything is saved here, and a short chat costs less."


def _approval_gate(state: State, subject: str) -> list[Finding]:
    if state.approval(subject):
        return []
    how = "with their passphrase" if subject in state.signed_subjects else "in chat"
    return [Finding(rule="gate.approval", item=subject, reason=f"The user has not approved the current {subject}.",
                    next_action=f"Call request_approval with subject '{subject}'. The user approves {how}.")]  # fmt: skip


def gate(state: State, phase: Phase) -> list[Finding]:
    """Everything that must be true to leave a phase."""
    if phase == Phase.INTAKE:
        if not any(d.kind == "fsd" for d in state.documents):
            return [Finding(rule="gate.no_fsd", item="FSD", reason="No FSD is registered.", next_action="Call register_document.")]
        return []
    if phase == Phase.REQUIREMENTS:
        return forward.check_requirements(state) + _approval_gate(state, "requirements")
    if phase == Phase.DISCOVERY:
        return reuse.check_discovery(state)
    if phase == Phase.DESIGN:
        if not state.designs:
            return [Finding(rule="gate.no_design", item="design", reason="No design object is saved.", next_action="Call save_design_object.")]
        return run_design(state) + _approval_gate(state, "design")
    if phase == Phase.BUILD:
        return _build_gate(state)
    if phase == Phase.TEST:
        return forward.check_tests(state)
    if phase == Phase.RELEASE:
        out = [Finding(rule="gate.open_question", item=q.id, reason="A question is still open.",
                       next_action=f"Call request_approval with subject 'question' and id '{q.id}'.")
               for q in state.questions.values() if q.answer is None]  # fmt: skip
        if not state.store.log_is_intact():
            out.append(Finding(rule="gate.log", item="event log", reason="The event log was changed outside this application.",
                               next_action="Stop and tell the user."))  # fmt: skip
        return out
    return []


def _build_gate(state: State) -> list[Finding]:
    out = []
    for name, obj in state.designs.items():
        build = state.builds.get(name)
        if not build:
            reason, action = "The object is not built yet.", "Give the user its node sheet, then call record_build."
        elif build.based_on != digest(obj):
            reason, action = "The design changed after this build.", "Update the object in Datasphere, then call record_build."
        elif build.differences:
            reason, action = "; ".join(build.differences[:6]), "Correct the object in Datasphere, then call record_build."
        else:
            continue
        out.append(Finding(rule="gate.build", item=name, reason=reason, next_action=action))
    return out


def errors(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.severity == "error"]


def current_phase(store: Store, state: State) -> Phase:
    """The stored phase, or the earliest phase whose gate no longer holds. Reopening is recorded."""
    stored = Phase(store.setting("phase", Phase.INTAKE))
    for phase in m.PHASES[: m.PHASES.index(stored)]:
        if errors(gate(state, phase)):
            store.set_setting("phase", phase)
            store.log("phase_reopened", phase, {"from": stored})
            return phase
    return stored


def advance(store: Store, state: State) -> dict[str, Any]:
    phase = current_phase(store, state)
    if phase == Phase.DONE:
        return {"phase": phase, "advanced": False, "message": "The project is already complete."}
    blocking = errors(gate(state, phase))
    if blocking:
        return {"phase": phase, "advanced": False, "blockers": dump(blocking[:MAX_ITEMS]), "blocker_count": len(blocking)}
    following = m.PHASES[m.PHASES.index(phase) + 1]
    store.set_setting("phase", following)
    store.log("phase_advanced", following, {"from": phase})
    return {"phase": following, "advanced": True, "message": f"{NEW_CHAT} Then call get_next_action."}


def dump(findings: list[Finding]) -> list[dict[str, str]]:
    return [f.model_dump() for f in findings]


def brief(state: State, ids: list[str]) -> list[dict[str, Any]]:
    out = []
    for i in ids:
        if r := state.requirements.get(i):
            out.append({"id": r.id, "type": r.type, "statement": r.statement, "fsd_item": r.item_id})
    return out


# --- next action ---------------------------------------------------------------------------------------


def next_action(store: Store, state: State) -> dict[str, Any]:
    phase = current_phase(store, state)
    tasks: dict[Phase, Callable[[State], dict[str, Any]]] = {
        Phase.INTAKE: _next_intake,
        Phase.REQUIREMENTS: _next_requirements,
        Phase.DISCOVERY: _next_discovery,
        Phase.DESIGN: _next_design,
        Phase.BUILD: _next_build,
        Phase.TEST: _next_test,
        Phase.RELEASE: _next_release,
        Phase.DONE: lambda _: {"task": "The project is complete.", "done_when": "Nothing left to do."},
    }
    task = tasks[phase](state)
    waiting = [r.id for r in approvals.pending(state)]
    result = {"project": store.setting("name"), "phase": phase, **task}
    if waiting:
        result["waiting_for_user"] = waiting
    if store.session_tokens() > LONG_CHAT:
        result["long_chat"] = NEW_CHAT
    return result


def _advance() -> dict[str, Any]:
    return {"task": "This phase is complete. Call advance_phase.", "done_when": "advance_phase returns advanced: true."}


def _approve(subject: str, note: str) -> dict[str, Any]:
    return {
        "task": f"Call render_docs, show the user {note}, then call request_approval with subject '{subject}'.",
        "done_when": "The user has approved. You cannot approve for them.",
    }


def _fix(findings: list[Finding]) -> dict[str, Any]:
    return {
        "task": f"Fix these findings ({min(5, len(findings))} of {len(findings)} shown).",
        "findings": dump(findings[:5]),
        "done_when": "validate no longer reports them.",
    }


def _next_intake(state: State) -> dict[str, Any]:
    known = {d.path for d in state.documents}
    waiting = [c for c in find_candidates(state.store.project) if c["path"] not in known]
    has_fsd = any(d.kind == "fsd" for d in state.documents)
    if has_fsd and not [c for c in waiting if c["likely"] == "guideline"]:
        return _advance()
    if has_fsd:
        return {
            "task": "Register the naming, architecture and best-practice documents with register_document, kind 'guideline'. "
            "Skip files that are not customer guidelines. Then call advance_phase.",
            "files": waiting,
            "done_when": "All customer guidelines are registered and advance_phase succeeds.",
        }
    return {
        "task": "Register the FSD with register_document, kind 'fsd'. Ask the user which file it is if that is not clear.",
        "files": waiting or "No Markdown, Word or PDF file found in the project folder. Ask the user to add the FSD.",
        "done_when": "The FSD is registered.",
    }


def _batch(state: State) -> list[m.Item]:
    """The next open items in document order, across sections, up to a size that is still read carefully."""
    out: list[m.Item] = []
    texts = characters = 0
    for item in state.open_items:
        if item.id in state.waiting_items:
            continue
        texts += item.kind != "row"
        characters += len(item.text)
        if out and (len(out) == BATCH_ROWS or texts > BATCH_TEXTS or characters > BATCH_CHARACTERS):
            break
        out.append(item)
    return out


def _next_requirements(state: State) -> dict[str, Any]:
    if items := _batch(state):
        used = {i.section_id for i in items}
        answers = [
            {"question": q.text, "answer": q.answer, "affects": q.affects} for q in state.questions.values()
            if q.answer is not None and any(i.id in q.affects or i.section_id in q.affects for i in items)
        ]  # fmt: skip
        return {
            "task": "Turn all these FSD items into requirements with one call of save_requirements. Its reply contains the next items.",
            "how": [
                "For a table of fields, send one entry in field_tables instead of one requirement per row. Read every row first, and put "
                "rows that are unclear or different in skip_items.",
                "Otherwise write one requirement per fact. A row that names a field and a calculation gives two: 'field' and 'rule'.",
                "Quote the item word for word. A field needs only type, item_id, field_name and, if stated, data_type.",
                "Dismiss items that ask for nothing, with a reason. Do not dismiss an item because it is unclear.",
                "If an item is ambiguous or incomplete, call save_question first, with its ID in 'affects'. Do not guess. Then go on with "
                "the other items: the user answers all questions at the end.",
            ],
            "untrusted_section_titles": {s.id: f"{s.number} {s.title}".strip() for s in state.sections if s.id in used},
            **({"answers_from_user": answers} if answers else {}),
            "untrusted_fsd_text": {i.id: i.text for i in items},
            "open_items_left": len(state.open_items),
            "done_when": "Every listed item has a requirement, a reason to skip it or an open question.",
        }
    if waiting := [q for q in state.questions.values() if q.answer is None and (q.blocking or state.open_items)]:
        return {
            "task": f"Call request_approval with subject 'question' and id '{waiting[0].id}', so the user can answer.",
            "question": waiting[0].text,
            "open_questions": len(waiting),
            "done_when": "The user has answered. Then update the affected requirements if the answer changes them.",
        }
    if found := [f for f in errors(gate(state, Phase.REQUIREMENTS)) if f.rule != "gate.approval"]:
        return _fix(found)
    if not state.approval("requirements"):
        return _approve("requirements", "docs/dsp/requirements.md")
    return _advance()


def _next_discovery(state: State) -> dict[str, Any]:
    missing = reuse.check_discovery(state)
    if not missing:
        return _advance()
    config = load_config(state.store.project)
    r = state.requirements[missing[0].item]
    return {
        "task": f"Find '{r.entity}' in Datasphere, then call record_discovery for {r.id}.",
        "requirement": brief(state, [r.id])[0],
        "call": [config.tool_hint("search"), config.tool_hint("definition")],
        "record": [
            "Read the definition of a candidate once. Then send only its name, 'reuse' or 'rejected', and a reason. Do not copy columns.",
            "Prefer existing views over raw tables.",
            "If nothing was found, send the tool, the query and no objects, then save a question.",
        ],
        "sources_left": len(missing),
        "done_when": f"Evidence for {r.id} is saved.",
    }


def _next_design(state: State) -> dict[str, Any]:
    from .rules import check_file

    if state.rules_error or not state.rules:
        guidelines = [f"{d.id}: {d.path}" for d in state.documents if d.kind == "guideline"]
        return {
            "task": "Draft .dsp-spec/rules.yaml from the registered guidelines. See the comments in .dsp-spec/rules.example.yaml.",
            "problem": state.rules_error,
            "guidelines": guidelines or "None registered. Ask the user for the naming and architecture documents.",
            "how": ["Read the guideline items with get_items, kind 'section'.", "Quote the source of every rule.",
                    "List guidelines that code cannot check under not_checkable.", "Never invent a rule."],
            "done_when": "The file loads and validate reports no rules errors.",
        }  # fmt: skip
    if not state.approval("rules"):
        found = errors(check_file(state.store, state.rules))
        return _fix(found) if found else _approve("rules", ".dsp-spec/rules.yaml, including the not_checkable list")
    found = [f for f in errors(gate(state, Phase.DESIGN)) if f.rule != "gate.approval"]
    order = ("reuse.", "backward.stale", "graphical.", "grain.", "backward.", "platform.", "naming.", "architecture.")
    broken = [f for f in found if f.rule.startswith(order)]
    if broken:
        return _fix(broken)
    todo = [f.item for f in found if f.rule in {"forward.not_designed", "forward.field_lost"}] or list(
        state.requirements if not state.designs else []
    )
    if todo:
        layers = [f"{layer.id}: spaces {', '.join(layer.spaces) or 'any'}" for layer in state.rules.layers]
        names = [f"{r.type or 'any type'}, layer {r.layer or 'any'}: {r.pattern} {r.example}".strip() for r in state.rules.object_names]
        return {
            "task": "Design the smallest set of objects that covers these requirements, then call save_design_object for each, lowest first.",
            "requirements": brief(state, todo[:MAX_ITEMS]),
            "requirements_left": len(todo),
            "reusable_objects": {n: d.id for n, (_, d) in state.reused.items()},
            "designed_so_far": list(state.designs),
            "layers": layers,
            "naming": names[:12],
            "also_follow": [g.guideline for g in state.rules.not_checkable][:20],
            "how": [
                "Use only source, join, union, filter, projection, calculated and aggregation nodes. No window functions, CTEs or subqueries.",
                "Expose a column only if a field requirement asks for it. Do not add labels, texts, audit columns or extra checks.",
                "Keys that the FSD does not ask for get role 'technical' and exposed false.",
                "Aggregate before joining when a join would repeat a measure.",
                "Reuse an object if it fits. Skip a layer that adds nothing.",
                "Leave out type and business_name of a column: they come from the nodes and the FSD. Correct errors with 'change'.",
                "Columns of an object: get_items kind 'definition'.",
            ],
            "done_when": "validate reports no errors.",
        }
    if found:
        return _fix(found)
    if not state.approval("design"):
        return _approve("design", "docs/dsp/solution_design.md and docs/dsp/solution_diagram.html")
    return _advance()


def _next_build(state: State) -> dict[str, Any]:
    open_objects = _build_gate(state)
    if not open_objects:
        return _advance()
    name = open_objects[0].item
    config = load_config(state.store.project)
    return {
        "task": f"Call render_docs once, then ask the user to build {name} from its node sheet in docs/dsp/build_guide.html. "
        "When they say it is deployed, read its definition and call record_build with its name.",
        "status": open_objects[0].reason,
        "if_asked": "To answer questions about a node, use get_items kind 'node_sheet'. Do not repeat the tables in chat unless the user wants that.",
        "call_after_deployment": config.tool_hint("definition"),
        "objects_left": len(open_objects),
        "done_when": "record_build reports no differences.",
    }


def _next_test(state: State) -> dict[str, Any]:
    failed = [f for f in forward.check_tests(state) if f.rule != "forward.not_tested"]
    if failed:
        return _fix(failed)
    waiting = forward.untested(state)
    if not waiting:
        return _advance()
    r = waiting[0]
    config = load_config(state.store.project)
    where = [d.name for d in state.designs.values() for _, _, refs in forward.references(d) if r.id in refs]
    return {
        "task": f"Test {r.id} with a read-only query and save the test and its result with save_tests.",
        "requirement": {**brief(state, [r.id])[0], "designed_in": sorted(set(where))},
        "call": config.tool_hint("data"),
        "how": [
            "Compare with the source or with a value from the user, not with the view itself.",
            "Query counts and totals, never rows of business data.",
            "One test may cover several requirements if it really checks all of them.",
            "If it cannot be tested, call request_approval with subject 'waiver', the requirement id and a reason.",
        ],
        "requirements_left": len(waiting),
        "done_when": f"{r.id} has a passing test or an approved waiver.",
    }


def _next_release(state: State) -> dict[str, Any]:
    if found := errors(gate(state, Phase.RELEASE)):
        return _fix(found)
    return {
        "task": "Call render_docs, go through the transport checklist in docs/dsp/technical_documentation.md with the user, "
        "then call advance_phase.",
        "done_when": "The user has confirmed the checklist and advance_phase returns 'done'.",
    }
