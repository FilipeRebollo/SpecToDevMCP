"""Saving tokens must not lose information that the agent needs."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from conftest import FIELDS, TABLES, Person, connect, design, to_design

from dsp_spec_driver import cli, hooks, server, service, usage, workflow
from dsp_spec_driver import models as m
from dsp_spec_driver.agent_files import quiet_skill, sync_tools
from dsp_spec_driver.capture import compact, find_definitions, unwrap
from dsp_spec_driver.state import State
from dsp_spec_driver.store import DriverError, Store, now


def csn(name: str, columns: list[tuple[str, str, bool]], query: Any = None) -> dict[str, Any]:
    """A definition the way Datasphere exports it."""
    elements: dict[str, Any] = {}
    for n, kind, key in columns:
        base, _, size = kind.rstrip(")").partition("(")
        cds = {"NVARCHAR": "cds.String", "DECIMAL": "cds.Decimal"}.get(base, "cds.Date")
        e: dict[str, Any] = {"@EndUserText.label": f"Label of {n}", "@Analytics.dimension": True, "type": cds}
        if base == "NVARCHAR":
            e["length"] = int(size)
        elif size:
            e["precision"], e["scale"] = map(int, size.split(","))
        if key:
            e.update(key=True, notNull=True)
        elements[n] = e
    body = {"kind": "entity", "@EndUserText.label": name, "@ObjectModel.modelingPattern": {"#": "DATA_STRUCTURE"}, "elements": elements}
    if query:
        body["query"] = query
    return {"definitions": {name: body}, "version": {"csn": "1.0"}, "meta": {"creator": "modeler"}}


JOINED = {"SELECT": {
    "from": {"join": "left", "args": [{"join": "inner", "args": [{"ref": ["VBAP"]}, {"ref": ["VBAK"]}], "on": []}, {"ref": ["KNA1"]}], "on": []},
    "columns": [{"ref": ["VBAP", "VBELN"]}, {"xpr": ["a", "*", "b"], "as": "NET_VALUE"}], "where": [{"ref": ["ABGRU"]}, "is", "null"],
}}  # fmt: skip


def read(project: Path, name: str, response: Any, style: str = "copilot") -> str | None:
    """Let the hook see a call, as the editor would. Returns the shortened response, if any."""
    text = json.dumps(response, indent=2)
    payload = {"cwd": str(project), "tool_name": "mcp__datasphere__get_object", "tool_input": {"space": "SALES_DEV", "name": name}}
    result = {"resultType": "success", "textResultForLlm": text} if style == "copilot" else [{"type": "text", "text": text}]
    out = hooks.handle("post-tool", {**payload, "tool_response": result}, style)
    if style == "copilot":
        return out["modifiedResult"]["textResultForLlm"] if out else None
    return out["hookSpecificOutput"]["updatedToolOutput"][0]["text"] if out else None


# --- definitions ---


def test_a_definition_keeps_every_column_type_key_and_label(project: Path, store: Store) -> None:
    columns = [(f"FIELD_{n}", "NVARCHAR(10)", n < 2) for n in range(100)]
    response = csn("BIG", columns)
    short = read(project, "BIG", response)
    assert short and len(short) < 0.25 * len(json.dumps(response, indent=2))
    for n, _, key in columns:
        assert f"{n}{'*' if key else ''} String(10) Label of {n}" in short
    stored = store.capture("BIG", "SALES_DEV")
    assert stored and [(c.name, c.key) for c in stored.columns] == [(n, k) for n, _, k in columns]
    assert json.loads(stored.full) == response["definitions"]["BIG"]  # the original is still available
    assert read(project, "BIG", response, "claude") == short


def test_a_very_wide_object_shows_details_for_what_the_fsd_needs(project: Path, store: Store) -> None:
    store.put(m.Requirement(id="R-1", type="field", statement="Show plant.", field_name="Delivering Plant", item_id="S1", quote="q", based_on=""))
    response = csn("WIDE", [(f"C{n}", "NVARCHAR(4)", n == 0) for n in range(300)])
    response["definitions"]["WIDE"]["elements"]["C250"]["@EndUserText.label"] = "Delivering plant"
    short = read(project, "WIDE", response) or ""
    assert "C250 String(4) Delivering plant" in short and "C0* String(4)" in short
    assert all(f"C{n}" in short for n in range(300))  # nothing disappears without a name
    full = service.get_items(store, "definition", ["SALES_DEV.WIDE"])["SALES_DEV.WIDE"]
    assert "C17 String(4) Label of C17" in full


def test_a_view_shows_its_sources_and_logic(project: Path) -> None:
    short = read(project, "V", csn("V", TABLES["VBAP"], JOINED)) or ""
    assert "Reads from: VBAP, VBAK, KNA1" in short
    assert "left join, inner join, calculated columns, filter" in short


@pytest.mark.parametrize(
    "response",
    [
        {"technicalName": "T", "spaceName": "S", "columns": [{"name": "A", "type": "string", "is_key": True}]},
        {"success": True, "data": {"kind": "entity", "name": "T", "elements": {"A": {"type": "cds.String", "key": True}}}},
        {"asset": {"name": "T", "fields": [{"columnName": "A", "dataType": "NVARCHAR(3)", "primaryKey": True}]}},
    ],
)
def test_other_server_formats_are_understood(response: Any) -> None:
    found = find_definitions(unwrap(json.dumps(response)), {"space": "S"})
    assert [(c.name, c.space, [(x.name, x.key) for x in c.columns]) for c in found] == [("T", "S", [("A", True)])]


# --- data and other responses ---


def test_query_results_are_never_stored(project: Path, store: Store) -> None:
    rows = [{"name": f"Miller {n}", "type": "retail", "city": "Porto Alegre", "blocked": None} for n in range(200)]
    for response in ({"columns": [{"name": "name", "type": "string"}], "rows": rows}, {"value": rows}, rows):
        read(project, "V", response)
    content = "\n".join(store.db.iterdump())
    assert store.all(m.Capture) == [] and "Miller" not in content and "Porto" not in content


def test_tables_keep_every_value_and_announce_what_is_left_out() -> None:
    rows = [{"id": n, "text": "a|b", "empty": "", "none": None, "half": None if n else "x"} for n in range(5)]
    assert compact(rows, 50).splitlines()[:3] == ["id|text|empty|half", "0|a\\|b|''|x", "1|a\\|b|''|null"]
    assert "[always null: none]" in compact(rows, 50)
    assert "3 of 5 rows left out" in compact(rows, 2)
    assert compact({"columns": ["A", "B"], "rows": [[1, 2], [3, 4]], "total": 9}, 50) == '{"total":9,"table":"(table 1)"}\ntable 1:\nA|B\n1|2\n3|4'
    mixed = [{"a": 1}, {"b": 2}, {"a": [1]}]
    assert json.loads(compact(mixed, 50)) == mixed


def test_errors_small_and_unknown_responses_are_untouched(project: Path) -> None:
    assert read(project, "V", {"ok": True}) is None
    payload = {"cwd": str(project), "toolName": "datasphere-get_object", "toolArgs": {}}
    error = {"resultType": "failure", "textResultForLlm": json.dumps(csn("V", TABLES["VBAP"] * 9))}
    assert hooks.handle("post-tool", {**payload, "toolResult": error}, "copilot") == {}
    text = {"resultType": "success", "textResultForLlm": "plain text " * 500}
    assert hooks.handle("post-tool", {**payload, "toolResult": text}, "copilot") == {}


def test_shortening_can_be_switched_off(project: Path, store: Store) -> None:
    path = project / ".dsp-spec" / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("compact_responses: true", "compact_responses: false"), encoding="utf-8")
    assert read(project, "VBAP", csn("VBAP", TABLES["VBAP"])) is None
    assert store.capture("VBAP")


def test_a_second_read_points_to_the_stored_copy_once(project: Path, store: Store) -> None:
    store.set_setting("phase", "discovery")
    store.set_setting("last_next_action", now())
    read(project, "VBAP", csn("VBAP", TABLES["VBAP"]))
    call = {"cwd": str(project), "tool_name": "mcp__datasphere__get_object", "tool_input": {"space": "SALES_DEV", "name": "VBAP"}}
    assert "SALES_DEV.VBAP" in hooks.handle("pre-tool", call, "copilot")["permissionDecisionReason"]
    assert hooks.handle("pre-tool", call, "copilot") == {}  # insisting reads it again
    store.set_setting("phase", "build")
    assert hooks.handle("pre-tool", call, "copilot") == {}


def test_select_star_is_refused(project: Path, store: Store) -> None:
    store.set_setting("last_next_action", now())
    for sql, allowed in (("SELECT * FROM V", False), ("select v.* from V v", False), ("SELECT COUNT(*) FROM V", True), ("SELECT A * B FROM V", True)):
        result = hooks.handle("pre-tool", {"cwd": str(project), "toolName": "datasphere-query", "toolArgs": {"sql": sql}}, "copilot")
        assert (result == {}) is allowed, sql


# --- less to write for the agent ---


def small_design() -> dict[str, Any]:
    obj = deepcopy(design())
    for c in obj["columns"]:
        del c["type"], c["business_name"]
    return obj


@pytest.mark.anyio
async def test_the_short_way_gives_the_same_project(project: Path, person: Person, store: Store, at_terminal: Any) -> None:
    async with connect(person) as s:
        await to_design(s, person, project)
        for table, requirement in (("VBAK", "R-011"), ("VBAP", "R-012"), ("KNA1", "R-013")):
            read(project, table, csn(table, TABLES[table]))
            result = await s.call("record_discovery", evidence={"requirement_ids": [requirement], "objects": [{"name": table, "verdict": "reuse"}]})
            assert result["status"] == "captured"
        for n in (1, 2, 3):  # the long way and the short way recorded the same facts
            old, new = store.get(m.Discovery, f"E-00{n}"), store.get(m.Discovery, f"E-00{n + 3}")
            assert old and new
            assert [(c.name, c.key) for c in old.objects[0].columns] == [(c.name, c.key) for c in new.objects[0].columns]
            assert new.objects[0].space == "SALES_DEV" and new.tool == "mcp__datasphere__get_object"

        # A mistake costs only the correction, not the whole object again.
        broken = small_design()
        broken["nodes"][6]["columns"][0]["expression"] = "KWMENG * PRICE"
        result = await s.call("save_design_object", object=broken)
        assert not result["saved"] and "change" in result["next"]
        assert not State(store).designs
        change = {"name": broken["name"], "nodes": [design()["nodes"][6]]}
        assert (await s.call("save_design_object", change=change))["saved"]
        assert len(json.dumps(change)) < 0.15 * len(json.dumps(broken))
        saved = State(store).designs[broken["name"]]
        assert [c.business_name for c in saved.columns] == list(FIELDS)
        assert [c.type for c in saved.columns] == ["String(10)", "String(6)", "Date", "String(10)", "String(3)", "Decimal(15,3)", "DECIMAL(15,2)"]

        await s.call("request_approval", subject="design")
        at_terminal("y", "")
        cli.approve()
        assert (await s.call("advance_phase"))["phase"] == "build"
        kinds = {"ORDER_DATE": "DATE", "QUANTITY": "DECIMAL(15,3)", "NET_VALUE": "DECIMAL(15,2)"}
        columns = [(c.name, kinds.get(c.name, "NVARCHAR(10)"), c.role == "key") for c in saved.columns]
        read(project, saved.name, csn(saved.name, columns[:-1], JOINED))
        result = await s.call("record_build", build={"object": saved.name})
        assert result["differences"] == ["Missing columns: NET_VALUE"] and result["status"] == "captured"
        with pytest.raises(Exception, match="Read it again"):
            await s.call("record_build", build={"object": saved.name})
        read(project, saved.name, csn(saved.name, columns, JOINED))
        assert (await s.call("record_build", build={"object": saved.name}))["matches_design"]


def test_an_object_nobody_has_read_cannot_be_recorded(store: Store) -> None:
    entry = m.DiscoveryIn(requirement_ids=["R-1"], objects=[m.DiscoveredObjectIn(name="V_INVENTED", space="S", verdict="reuse")])
    with pytest.raises(DriverError, match="no stored definition of V_INVENTED"):
        service._fill_discovery(store, entry)


def test_a_change_can_add_and_delete(store: Store) -> None:
    store.put(m.DesignObject(**design()))
    extra = {"type": "filter", "name": "Positive", "input": "Customer", "expression": "LAND1 = 'BR'"}
    join = {**design()["nodes"][5], "right": "Positive"}
    change = m.DesignChange(name=design()["name"], nodes=[extra, join], delete=["columns.QUANTITY"], fields={"grain": "New grain"})
    result = service._apply_change(store, change)
    names = [n.name for n in result.nodes]
    assert names.index("Customer") < names.index("Positive") < names.index("Join_Customer")
    assert "QUANTITY" not in [c.name for c in result.columns] and result.grain == "New grain"
    for wrong in ({"fields": {"nodes": []}}, {"fields": {"approved": True}}, {"delete": ["columns.NOPE"]}):
        with pytest.raises(DriverError):
            service._apply_change(store, m.DesignChange(name=design()["name"], **wrong))


# --- fixed costs ---


@pytest.mark.anyio
async def test_tool_definitions_stay_small_and_valid(project: Path) -> None:
    tools = await server.mcp.list_tools()
    assert len(tools) == 15
    assert sum(len(json.dumps({"n": t.name, "d": t.description, "s": t.input_schema})) for t in tools) < 20_500  # a guard against growth; field_tables added 1,150 and saves far more
    for t in tools:
        defined = set(t.input_schema.get("$defs", {}))
        used = {r.split('"')[0] for r in json.dumps(t.input_schema).split("#/$defs/")[1:]}
        assert used <= defined


def test_only_named_tools_are_offered(project: Path) -> None:
    path = project / ".mcp.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["mcpServers"]["datasphere"] = {"command": "mine"}  # a server configured in the project gets the filter too
    path.write_text(json.dumps(data), encoding="utf-8")
    assert len(sync_tools(project, "datasphere", ["search", "get_object"])) == 2
    entry = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert entry["datasphere"]["tools"] == ["search", "get_object"] and "tools" not in entry["dsp-spec-driver"]
    agent = (project / ".github" / "agents" / "dsp-spec.agent.md").read_text(encoding="utf-8")
    assert "'datasphere/search', 'datasphere/get_object']" in agent and "datasphere/*" not in agent


def test_a_quiet_skill_keeps_its_content(tmp_path: Path) -> None:
    path = tmp_path / "SKILL.md"
    path.write_bytes(b"---\r\nname: naming\r\n---\r\n# Rules\r\n")
    assert quiet_skill(path) and not quiet_skill(path)
    assert path.read_bytes().endswith(b"---\r\n# Rules\r\n") and b"disable-model-invocation: true" in path.read_bytes()


def test_usage_report_and_long_chat_hint(project: Path, store: Store) -> None:
    read(project, "BIG", csn("BIG", [(f"F_{n}", "NVARCHAR(10)", n == 0) for n in range(80)]))
    text = usage.report(store)
    assert "mcp__datasphere__get_object" in text and "Shortening saved" in text
    assert "long_chat" not in workflow.next_action(store, State(store))
    store.add_usage("x", False, 0, 300_000, 300_000)
    assert "new chat" in workflow.next_action(store, State(store))["long_chat"]
    hooks.handle("session-start", {"cwd": str(project), "source": "resume"}, "copilot")
    assert store.session_tokens() > 60_000


def test_a_project_from_the_first_version_still_opens(project: Path) -> None:
    old = Store(project)
    for table in ("usage", "capture", "draft"):
        old.db.execute(f"DROP TABLE {table}")
    old.close()
    store = Store(project)
    assert store.capture("X") is None and store.session_tokens() == 0
