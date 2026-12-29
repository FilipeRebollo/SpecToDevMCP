"""What each MCP tool does. Kept apart from the protocol code so it can be tested directly."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Literal

from pydantic import ValidationError

from . import models as m
from . import workflow
from .analysis import analyze_object, family, inputs
from .capture import describe
from .documents import normalize, register
from .models import PHASES, Finding, Phase
from .state import State
from .store import DriverError, Store, digest, now, redact
from .validators import forward, run_design

STORED_EXCERPT = 4000
ItemKind = Literal[
    "section", "item", "requirement", "question", "decision", "discovery", "design_object", "test", "node_sheet", "definition", "definition_full"
]  # fmt: skip


def need_phase(store: Store, state: State, earliest: Phase) -> None:
    phase = workflow.current_phase(store, state)
    if PHASES.index(phase) < PHASES.index(earliest):
        raise DriverError(f"Not possible yet: the project is in phase '{phase}', and this needs '{earliest}'. Call get_next_action.")


def status(store: Store) -> dict[str, Any]:
    state = State(store)
    phase = workflow.current_phase(store, state)
    untested = forward.untested(state)
    built = sum(1 for n, d in state.designs.items() if (b := state.builds.get(n)) and not b.differences and b.based_on == digest(d))
    blocking = workflow.gate(state, phase)
    return {
        "project": store.setting("name"),
        "phase": phase,
        "fsd_items": {"total": len(state.fsd_items), "open": len(state.open_items), "skipped": sum(map(state.is_dismissed, state.fsd_items.values()))},
        "requirements": dict(Counter(r.type for r in state.requirements.values())),
        "open_questions": [q.id for q in state.questions.values() if q.answer is None],
        "decisions_not_approved": [d for d in state.decisions if not state.decision_approved(d)],
        "design_objects": {"total": len(state.designs), "built": built},
        "requirements_tested": {"total": len(state.requirements), "open": len(untested)},
        "approvals": {s: bool(state.approval(s)) for s in ("requirements", "rules", "design")},
        "blocking_this_phase": dict(Counter(f.rule for f in workflow.errors(blocking))),
        "warnings": sum(f.severity == "warning" for f in blocking),
    }


def get_items(store: Store, kind: ItemKind, ids: list[str]) -> dict[str, Any]:
    state = State(store)
    if kind == "node_sheet":
        from .render.sheets import node_sheet

        return {i: node_sheet(state, i) for i in ids[:2]}
    out: dict[str, Any] = {}
    for i in ids:
        if kind in {"definition", "definition_full"}:
            space, _, short = i.rpartition(".")
            c = store.capture(short, space)
            out[i] = None if not c else describe(c) if kind == "definition" else c.full
        elif kind == "section":
            found = [x for x in state.items if x.section_id == i and not x.removed]
            out[i] = {"untrusted_document_text": {x.id: x.text for x in found}} if found else None
        elif kind == "item":
            item = next((x for x in state.items if x.id == i), None)
            out[i] = {"untrusted_document_text": item.text, "skipped": item.dismissed_reason, "removed": item.removed} if item else None
        else:
            groups: dict[str, dict[str, Any]] = {
                "requirement": state.requirements, "question": state.questions, "decision": state.decisions,
                "discovery": state.discoveries, "design_object": state.designs, "test": state.tests,
            }  # fmt: skip
            entity = groups[kind].get(i)
            out[i] = entity.model_dump(mode="json", exclude_defaults=True, exclude={"based_on"}) if entity else None
    missing = [i for i, v in out.items() if v is None]
    result = {i: v for i, v in out.items() if v is not None}
    return {**result, "not_found": missing} if missing else result


def register_document(store: Store, path: str, kind: Literal["fsd", "guideline"]) -> dict[str, Any]:
    result: dict[str, Any] = dict(register(store, path, kind))
    state = State(store)
    result["phase"] = workflow.current_phase(store, state)
    return result


# --- requirements ---


def _read_row(text: str, columns: list[str]) -> tuple[dict[str, str], list[str]]:
    """Cells of the named columns, and the parts of the row that belong to none of them."""
    cells: dict[str, str] = {}
    unknown = []
    for part in text.split(" | "):
        column = next((c for c in sorted(columns, key=len, reverse=True) if part.startswith(f"{c}: ") and c not in cells), None)
        if column:
            cells[column] = part[len(column) + 2 :]
        else:
            unknown.append(part)
    return cells, unknown


def _expand_table(state: State, table: m.FieldTable) -> tuple[list[m.RequirementIn], list[Finding]]:
    """Requirements for the open rows of a field table. A row is left open if any part of it is not accounted for."""
    ends = [state.fsd_items.get(i) for i in (table.first_item, table.last_item)]
    first, last = ends
    if not first or not last or first.section_id != last.section_id or first.order > last.order:
        raise DriverError(f"'{table.first_item}' to '{table.last_item}' is not a range of items in one FSD section.")
    columns = [table.name_column, *table.type_columns, *table.rule_columns, *table.ignore_columns]
    if len(set(columns)) != len(columns):
        raise DriverError("Name each column only once in a field table.")
    skip = state.waiting_items | set(table.skip_items)
    no_rule = {normalize(v).lower() for v in table.no_rule_values} | {"-", "–", "n/a"}
    out: list[m.RequirementIn] = []
    problems: dict[str, list[str]] = {}
    for item in state.open_items:
        if not first.order <= item.order <= last.order or item.id in skip:
            continue
        cells, unknown = _read_row(item.text, columns)
        name = cells.get(table.name_column, "")
        kind = " ".join(cells[c] for c in table.type_columns if c in cells)
        rules = [(c, cells[c]) for c in table.rule_columns if c in cells and cells[c].lower() not in no_rule]
        if item.kind != "row" or not name:
            problem = f"No cell '{table.name_column}' in this item."
        elif unknown:
            headers = sorted({p.split(": ")[0][:60] if ": " in p else "text without a header" for p in unknown})
            problem = f"These columns are in none of the lists: {', '.join(headers)}."
        elif len(name) > 128 or len(kind) > 60 or any(not 3 <= len(cell) <= 500 for _, cell in rules):
            problem = "A cell is too long, or too short to be a rule."
        else:
            found: list[dict[str, Any]] = [{"type": "field", "field_name": name, "data_type": kind or None}]
            found += [{"type": "rule", "statement": f"{name}, {c}: {cell}", "quote": cell} for c, cell in rules]
            out += [m.RequirementIn.model_validate({**f, "item_id": item.id}) for f in found]
            continue
        problems.setdefault(problem, []).append(item.id)
    action = "Name the column in type_columns, rule_columns or ignore_columns, or save these rows one by one."
    return out, [Finding(rule="forward.field_table", item=", ".join(ids), reason=p, next_action=action) for p, ids in problems.items()]


def save_requirements(
    store: Store, requirements: list[m.RequirementIn], dismissed: list[m.DismissedItems], remove: list[str],
    field_tables: list[m.FieldTable] | None = None,
) -> dict[str, Any]:  # fmt: skip
    state = State(store)
    need_phase(store, state, Phase.REQUIREMENTS)
    saved, rejected = [], []
    from_tables: list[m.RequirementIn] = []
    for table in field_tables or []:
        rows, problems = _expand_table(state, table)
        done = {r.item_id for r in from_tables}
        from_tables += [r for r in rows if r.item_id not in done]  # ranges may overlap
        rejected += problems
        left_out = {"columns": table.ignore_columns, "values": table.no_rule_values}
        if rows and any(left_out.values()):
            store.log("table_parts_left_out", f"{table.first_item} to {table.last_item}", left_out)
    requirements = [*requirements, *from_tables]
    for r in requirements:
        if r.type == "field" and r.field_name:
            item = state.fsd_items.get(r.item_id or "")
            quoted = r.quote or (r.field_name if item and normalize(r.field_name).lower() in item.text.lower() else None)
            r = r.model_copy(update={"statement": r.statement.strip() or f"Show {r.field_name}.", "quote": quoted})
        problem = forward.requirement_problem(state, r)
        if not r.statement.strip():
            problem = ("The statement is empty.", "Write the requirement in one sentence.")
        if r.id and r.id not in state.requirements:
            problem = (f"Requirement '{r.id}' does not exist.", "Leave id empty to create one.")
        if not problem and r.type == "field":
            twin = next((x for x in state.requirements.values() if x.id != r.id and x.type == "field" and x.item_id == r.item_id
                         and x.item_id and (x.field_name or "").lower() == (r.field_name or "").lower()), None)  # fmt: skip
            if twin:
                problem = (f"{twin.id} already covers this field of {r.item_id}.", f"Update {twin.id} instead.")
        if problem:
            rejected.append(Finding(rule="forward.origin", item=r.id or r.statement[:60], reason=problem[0], next_action=problem[1]))
            continue
        key = r.id or store.next_id(m.Requirement, "R-")
        origin = state.ref_hash(r.item_id or r.decision_id or "")
        entity = m.Requirement.model_validate({**r.model_dump(), "id": key, "based_on": origin, "quote": normalize(r.quote or "") or None})
        store.put(entity)
        state.requirements[key] = entity
        store.log("requirement_saved", key, digest(entity))
        saved.append(key)
    for group in dismissed:
        for i in group.item_ids:
            item = state.fsd_items.get(i)
            if not item:
                rejected.append(Finding(rule="forward.unknown_item", item=i, reason="This FSD item does not exist.", next_action="Check the ID."))
                continue
            store.put(item.model_copy(update={"dismissed_reason": group.reason, "dismissed_text": item.text}))
            store.log("item_skipped", i, group.reason)
    for i in remove:
        if i in state.requirements:
            store.delete(m.Requirement, i)
            store.log("requirement_removed", i)
    after = State(store)
    phase = workflow.current_phase(store, after)
    result: dict[str, Any] = {
        "saved": saved if len(saved) <= 30 else f"{len(saved)} requirements, {saved[0]} to {saved[-1]}",
        "rejected": workflow.dump(rejected), "open_items_left": len(after.open_items), "phase": phase,
    }  # fmt: skip
    if phase == Phase.REQUIREMENTS:  # the next batch comes with the reply, which saves the agent a round trip
        following = workflow.next_action(store, after)
        if "untrusted_fsd_text" in following:
            following.pop("how")  # already in the chat
        result["next_task"] = {k: v for k, v in following.items() if k not in {"project", "phase", "open_items_left"}}
    return result


def save_question(store: Store, question: m.QuestionIn) -> dict[str, Any]:
    key = store.next_id(m.Question, "Q-")
    store.put(m.Question(id=key, **question.model_dump()))
    store.log("question_saved", key, question.text)
    if store.setting("phase") == Phase.REQUIREMENTS:
        return {"saved": key, "next": "Go on with the other items. The user answers all questions when only those are left."}
    return {"saved": key, "next": f"Call request_approval with subject 'question' and id '{key}' so the user can answer."}


def save_decision(store: Store, decision: m.DecisionIn) -> dict[str, Any]:
    state = State(store)
    if decision.choice not in decision.options:
        raise DriverError("'choice' must be exactly one of the options.")
    unknown = [r for r in decision.requirement_ids if r not in state.requirements]
    if unknown or (decision.question_id and decision.question_id not in state.questions):
        raise DriverError(f"Unknown reference: {', '.join(unknown) or decision.question_id}.")
    if decision.id and decision.id not in state.decisions:
        raise DriverError(f"Decision '{decision.id}' does not exist. Leave id empty to create one.")
    key = decision.id or store.next_id(m.Decision, "D-")
    entity = m.Decision.model_validate({**decision.model_dump(), "id": key, "author": "agent", "created_at": now()})
    store.put(entity)
    store.log("decision_saved", key, digest(entity))
    return {"saved": key, "status": "proposed", "next": f"Call request_approval with subject 'decision' and id '{key}'."}


# --- discovery ---


def _words(text: str) -> set[str]:
    return {w.upper() for w in re.findall(r"[A-Za-z0-9_]+", text)}


def _check_names(names: list[str], excerpt: str) -> None:
    """Every recorded name must appear in the response the agent supplies."""
    present, upper = _words(excerpt), excerpt.upper()
    absent = [n for n in names if n.upper() not in present and n.upper() not in upper]
    if absent:
        raise DriverError(
            f"Not found in response_excerpt: {', '.join(absent[:10])}. Copy the part of the response that shows these names. "
            "Never record an object or column that the tool did not return."
        )


def _need_evidence(entry: m.StoredEvidence, what: str) -> None:
    if not (entry.tool and entry.query and entry.executed_at and entry.response_excerpt):
        raise DriverError(
            f"{what} Read it with the Datasphere tool first. If hooks are off, also send tool, query, executed_at, response_excerpt and the columns."
        )


def _fill_discovery(store: Store, evidence: m.DiscoveryIn) -> tuple[m.DiscoveryIn, bool]:
    """Complete the entry from what the hooks saw, so the agent does not have to copy definitions."""
    objects: list[m.DiscoveredObjectIn] = []
    calls: list[tuple[str, str, str]] = []
    open_names: list[str] = []
    for o in evidence.objects:
        stored = None if o.columns else store.capture(o.name, o.space)
        if stored:
            columns = [m.ObjectColumn(name=c.name, type=c.type, key=c.key) for c in stored.columns]
            o = o.model_copy(update={"space": stored.space or o.space, "type": stored.type, "columns": columns})
            calls.append((stored.tool, stored.query, stored.at))
        elif not o.columns and o.verdict == "rejected" and (call := store.seen(o.name)):
            calls.append(call)  # rejected from the search result, without reading the definition
        else:
            open_names += [o.name, *(c.name for c in o.columns)]
        if o.verdict == "reuse" and not o.space:
            raise DriverError(f"The space of {o.name} is not known. Send it.")
        objects.append(o)
    if open_names:
        _need_evidence(evidence, f"There is no stored definition of {open_names[0]}.")
        _check_names(open_names, evidence.response_excerpt)
    captured = not open_names or store.has_receipt(evidence.tool, open_names)
    if not objects:
        if not (evidence.tool and evidence.query):
            raise DriverError("Name the tool and the query of the search that found nothing.")
        captured = store.has_receipt(evidence.tool, [])
    update: dict[str, Any] = {"objects": objects, "executed_at": evidence.executed_at or now()}
    if calls and not evidence.tool:
        update.update(tool=calls[0][0], query="; ".join(dict.fromkeys(c[1] for c in calls))[:2000], executed_at=calls[0][2])
    return evidence.model_copy(update=update), captured


def record_discovery(store: Store, evidence: m.DiscoveryIn) -> dict[str, Any]:
    state = State(store)
    need_phase(store, state, Phase.DISCOVERY)
    if unknown := [r for r in evidence.requirement_ids if r not in state.requirements]:
        raise DriverError(f"Unknown requirement: {', '.join(unknown)}.")
    for o in evidence.objects:
        if o.verdict == "rejected" and not o.reason.strip():
            raise DriverError(f"Give a reason for rejecting {o.name}.")
    evidence, captured = _fill_discovery(store, evidence)
    key = store.next_id(m.Discovery, "E-")
    data = evidence.model_dump()
    data.update(query=redact(evidence.query), response_excerpt=redact(evidence.response_excerpt)[:STORED_EXCERPT])
    entity = m.Discovery.model_validate({**data, "id": key, "status": "captured" if captured else "claimed"})
    store.put(entity)
    store.log("discovery_recorded", key, digest(entity))
    result: dict[str, Any] = {"saved": key, "status": entity.status}
    if not captured:
        result["note"] = "No hook saw this call, so the user will be asked to check it."
    if no_columns := [o.name for o in evidence.objects if o.verdict == "reuse" and not o.columns]:
        result["next"] = f"Read the definition of {', '.join(no_columns)} and record columns, types and keys. They are needed for the design."
    return result


# --- design ---


def object_findings(state: State, name: str) -> list[Finding]:
    """Findings about one object, leaving out whole-project coverage."""
    own = [f for f in run_design(state) if f.item == name or f.item.startswith(name + ".")]
    return [f for f in own if not f.rule.startswith(("forward.", "rules.")) and f.rule != "backward.stale_design"]


def _apply_change(store: Store, change: m.DesignChange) -> m.DesignObjectIn:
    """Merge corrections into the rejected version if there is one, otherwise into the saved object."""
    base = store.get(m.DesignObjectIn, change.name) or store.get(m.DesignObject, change.name)
    if not base:
        raise DriverError(f"There is no saved or rejected version of '{change.name}'. Send the complete object.")
    data = base.model_dump(mode="json", exclude={"based_on"})
    groups: dict[str, list[Any]] = {
        "nodes": change.nodes, "columns": change.columns, "associations": change.associations, "parameters": change.parameters,
    }  # fmt: skip
    if wrong := [k for k in change.fields if k not in data or k in groups or k == "name"]:
        raise DriverError(f"Not a field that can be set here: {', '.join(wrong)}.")
    data.update(change.fields)
    for entry in change.delete:
        group, _, name = entry.partition(".")
        if group not in groups or name not in {x["name"] for x in data[group]}:
            raise DriverError(f"Nothing to delete at '{entry}'. Use for example 'columns.NAME'.")
        data[group] = [x for x in data[group] if x["name"] != name]
    for group, entries in groups.items():
        new = {e.name: e.model_dump(mode="json") for e in entries}
        data[group] = [new.pop(x["name"], x) for x in data[group]] + list(new.values())
    try:
        merged = m.DesignObjectIn.model_validate(data)
    except ValidationError as error:
        raise DriverError("; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])) from error
    return merged.model_copy(update={"nodes": _build_order(merged.nodes)})


def _build_order(nodes: list[m.Node]) -> list[m.Node]:
    """Inputs before the nodes that use them. An added node may have arrived last."""
    out: list[m.Node] = []
    waiting = list(nodes)
    known = {n.name for n in nodes}
    while waiting:
        done = {n.name for n in out}
        ready = next((n for n in waiting if all(i in done or i not in known for i in inputs(n))), None)
        if ready is None:
            return nodes  # a cycle: let the validator report it
        waiting.remove(ready)
        out.append(ready)
    return out


def _complete(state: State, obj: m.DesignObjectIn) -> m.DesignObjectIn:
    """Fill in what the server already knows: column types from the nodes, business names from the FSD."""
    produced = analyze_object(obj, state.sources_for(obj.name), state.allowed).output.columns
    columns = []
    for c in obj.columns:
        named = [r.field_name for i in c.mapped_to if (r := state.requirements.get(i)) and r.field_name]
        business = c.business_name.strip() or (named[0] if named else c.name.replace("_", " ").title())
        columns.append(c.model_copy(update={"type": c.type.strip() or produced.get(c.name) or "", "business_name": business}))
    return obj.model_copy(update={"columns": columns})


def save_design_object(store: Store, obj: m.DesignObjectIn | None, change: m.DesignChange | None, remove: str | None) -> dict[str, Any]:
    state = State(store)
    need_phase(store, state, Phase.DESIGN)
    if sum(map(bool, (obj, change, remove))) != 1:
        raise DriverError("Send one of: a complete object, a change to an existing one, or the name of one to remove.")
    if change:
        obj = _apply_change(store, change)
    if remove:
        if remove not in state.designs:
            raise DriverError(f"Design object '{remove}' does not exist.")
        store.delete(m.DesignObject, remove)
        store.delete(m.DesignObjectIn, remove)
        store.delete(m.Build, remove)
        store.log("design_removed", remove)
        return {"removed": remove}
    assert obj
    if obj.name in state.reused:
        raise DriverError(f"'{obj.name}' is an existing object. Give the new object another name.")
    obj = _complete(state, obj)
    refs = {r for _, _, ids in forward.references(obj) for r in ids}
    entity = m.DesignObject.model_validate({**obj.model_dump(), "based_on": {r: h for r in sorted(refs) if (h := state.ref_hash(r))}})
    previous = store.get(m.DesignObject, obj.name)
    store.put(entity)
    after = State(store)
    findings = object_findings(after, obj.name)
    errors = workflow.errors(findings)
    if errors:
        if previous:
            store.put(previous)
        else:
            store.delete(m.DesignObject, obj.name)
        store.put(m.DesignObjectIn.model_validate(entity.model_dump(exclude={"based_on"})))
        return {
            "saved": False, "error_count": len(errors), "findings": workflow.dump(errors[: workflow.MAX_ITEMS]),
            "next": "Send only the corrections with 'change'. This version is kept as the starting point.",
        }  # fmt: skip
    store.delete(m.DesignObjectIn, obj.name)
    store.log("design_saved", obj.name, digest(entity))
    open_ids = [f.item for f in forward.check_design(after) if f.rule in {"forward.not_designed", "forward.field_lost"}]
    return {"saved": obj.name, "warnings": workflow.dump(findings), "requirements_not_designed": open_ids[:30]}


# --- build and test ---


def _fill_build(store: Store, state: State, obj: m.DesignObject, build: m.BuildIn) -> tuple[m.BuildIn, bool, int]:
    if build.columns:
        names = [build.object, *build.sources, *(c.name for c in build.columns)]
        _need_evidence(build, f"The columns of {build.object} need evidence.")
        _check_names(names, build.response_excerpt)
        return build, store.has_receipt(build.tool, names), 0
    stored = store.capture(obj.name, obj.space) or store.capture(obj.name)
    if not stored:
        _need_evidence(build, f"There is no stored definition of {obj.name}.")
        raise DriverError("Send the columns too.")
    previous = state.builds.get(obj.name)
    approval = state.approval("design")
    if (previous and stored.seq <= previous.capture_seq) or (approval and stored.at < approval.approved_at):
        raise DriverError(f"The stored definition of {obj.name} is from before the last change. Read it again, then repeat this call.")
    sources = stored.sources or build.sources
    if not sources:
        raise DriverError("The stored definition does not show what the object reads from. Send 'sources'.")
    update: dict[str, Any] = {
        "columns": [m.ObjectColumn(name=c.name, type=c.type, key=c.key) for c in stored.columns], "sources": sources,
        "tool": stored.tool, "query": stored.query, "executed_at": stored.at,
    }  # fmt: skip
    if stored.sources:
        known = {"inner", "left", "right", "full", "cross"}
        update["joins"] = [m.BuiltJoin(join_type=j) for j in stored.joins if j in known]  # type: ignore[arg-type]
    return build.model_copy(update=update), bool(stored.sources), stored.seq


def record_build(store: Store, build: m.BuildIn) -> dict[str, Any]:
    state = State(store)
    need_phase(store, state, Phase.BUILD)
    obj = state.designs.get(build.object)
    if not obj:
        raise DriverError(f"'{build.object}' is not in the approved design.")
    build, captured, seq = _fill_build(store, state, obj, build)
    data = build.model_dump()
    data.update(query=redact(build.query), response_excerpt=redact(build.response_excerpt)[:STORED_EXCERPT], capture_seq=seq)
    entity = m.Build.model_validate(
        {**data, "status": "captured" if captured else "claimed", "based_on": digest(obj), "differences": differences(obj, build)}
    )
    store.put(entity)
    store.log("build_recorded", obj.name, {"differences": entity.differences, "status": entity.status})
    return {"object": obj.name, "matches_design": not entity.differences, "differences": entity.differences, "status": entity.status}


def differences(obj: m.DesignObjectIn, build: m.BuildIn) -> list[str]:
    out = []
    wanted, found = {c.name: c for c in obj.columns}, {c.name: c for c in build.columns}
    if missing := [n for n in wanted if n not in found]:
        out.append(f"Missing columns: {', '.join(missing)}")
    if extra := [n for n in found if n not in wanted]:
        out.append(f"Columns not in the design: {', '.join(extra)}")
    for n in wanted.keys() & found.keys():
        a, b = family(wanted[n].type), family(found[n].type)
        if a and b and a != b:
            out.append(f"{n} is {found[n].type}, but the design says {wanted[n].type}")
    keys = {c.name for c in build.columns if c.key}
    optional = obj.semantic_usage in {"fact", "analytic_model"} and not keys
    if not optional and keys != set(obj.keys):
        out.append(f"Keys are {sorted(keys) or 'not set'}, but the design says {sorted(obj.keys)}")
    sources = {n.object for n in obj.nodes if isinstance(n, m.SourceNode)}
    if set(build.sources) != sources:
        out.append(f"Sources are {sorted(set(build.sources))}, but the design says {sorted(sources)}")
    if build.joins is not None:
        planned = Counter(n.join_type for n in obj.nodes if isinstance(n, m.JoinNode))
        built = Counter(j.join_type for j in build.joins)
        if planned != built:
            out.append(f"Joins are {dict(built)}, but the design says {dict(planned)}")
    return sorted(out)


def save_tests(store: Store, tests: list[m.TestIn]) -> dict[str, Any]:
    state = State(store)
    need_phase(store, state, Phase.TEST)
    saved, rejected = {}, []
    for t in tests:
        problem = None
        if unknown := [r for r in t.requirement_ids if r not in state.requirements]:
            problem = f"Unknown requirement: {', '.join(unknown)}."
        elif t.object not in state.designs:
            problem = f"'{t.object}' is not a design object."
        elif t.id and t.id not in state.tests:
            problem = f"Test '{t.id}' does not exist."
        elif t.result and t.object.upper() not in (t.result.query + t.result.response_excerpt).upper():
            problem = f"The query does not read {t.object}, so it does not test it."
        if problem:
            rejected.append({"test": t.id or t.steps[:60], "reason": problem})
            continue
        key = t.id or store.next_id(m.Test, "T-")
        data = t.model_dump()
        evidence = None
        if t.result:
            data["result"].update(query=redact(t.result.query), response_excerpt=redact(t.result.response_excerpt)[:1000])
            evidence = "captured" if store.has_receipt(t.result.tool, []) else "claimed"
        based_on = {r: state.ref_hash(r) for r in t.requirement_ids} | {t.object: digest(state.designs[t.object])}
        entity = m.Test.model_validate({**data, "id": key, "evidence_status": evidence, "based_on": based_on})
        store.put(entity)
        store.log("test_saved", key, {"status": t.result.status if t.result else "not run", "evidence": evidence})
        saved[key] = t.result.status if t.result else "not run"
    left = [r.id for r in forward.untested(State(store))]
    return {"saved": saved, "rejected": rejected, "requirements_left": len(left), "next_requirements": left[:15]}


def validate(store: Store, object_name: str | None) -> dict[str, Any]:
    state = State(store)
    phase = workflow.current_phase(store, state)
    if object_name:
        if object_name not in state.designs:
            raise DriverError(f"Design object '{object_name}' does not exist.")
        findings = object_findings(state, object_name)
    else:
        findings = workflow.gate(state, phase)
    findings = sorted(findings, key=lambda f: f.severity)
    errors = workflow.errors(findings)
    return {
        "phase": phase,
        "passed": not errors,
        "errors": len(errors),
        "warnings": len(findings) - len(errors),
        "findings": workflow.dump(findings[:20]),
    }


