"""The whole process with the sample FSD, through a real MCP client."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import TABLES, Person, Session, ToolFailed, connect, design, to_design, to_requirements
from mcp import Client, StdioServerParameters

from dsp_spec_driver import cli

pytestmark = pytest.mark.anyio


async def test_1_rejects_an_unrequested_label_field(project: Path, person: Person) -> None:
    async with connect(person) as s:
        await to_design(s, person, project)
        obj = design()
        obj["nodes"][-1]["columns"].append({"column": "NAME1", "rename_to": "CUSTOMER_NAME"})
        label = {"name": "CUSTOMER_NAME", "business_name": "Customer Name", "type": "NVARCHAR(35)", "role": "attribute"}
        obj["columns"].append(label)
        result = await s.call("save_design_object", object=obj)
        assert result["saved"] is False
        assert [f["rule"] for f in result["findings"]] == ["backward.unmapped_column"]

        # Hiding behind the requirement for the customer number does not work either.
        label["mapped_to"] = ["R-004"]
        result = await s.call("save_design_object", object=obj)
        assert "backward.duplicate_mapping" in [f["rule"] for f in result["findings"]]


async def test_1b_an_invented_requirement_cannot_be_quoted(project: Path, person: Person) -> None:
    async with connect(person) as s:
        await to_requirements(s)
        invented = {"type": "field", "statement": "Show the customer name.", "item_id": "S02.04", "quote": "Customer Name", "field_name": "Customer Name"}
        result = await s.call("save_requirements", requirements=[invented])
        assert not result["saved"]
        assert "quote" in result["rejected"][0]["reason"]


async def test_2_detects_a_missing_fsd_field(project: Path, person: Person) -> None:
    async with connect(person) as s:
        await to_requirements(s)
        # Forgotten while reading the FSD.
        await s.call("save_requirements", remove=["R-005"])
        found = await s.call("validate")
        assert any(f["rule"] == "forward.open_item" and "S02.05" in f["reason"] for f in found["findings"])
        assert not (await s.call("advance_phase"))["advanced"]


async def test_2b_detects_a_field_missing_in_the_design(project: Path, person: Person) -> None:
    async with connect(person) as s:
        await to_design(s, person, project)
        obj = design()
        obj["columns"] = [c for c in obj["columns"] if c["name"] != "CUSTOMER_COUNTRY"]
        assert (await s.call("save_design_object", object=obj))["requirements_not_designed"] == ["R-005"]
        result = await s.call("advance_phase")
        assert any(b["rule"] == "forward.not_designed" and b["item"] == "R-005" for b in result["blockers"])


async def test_3_rejects_a_window_function(project: Path, person: Person) -> None:
    async with connect(person) as s:
        await to_design(s, person, project)
        obj = design()
        obj["nodes"][6]["columns"][0]["expression"] = "SUM(KWMENG * NETPR) OVER (PARTITION BY VBELN)"
        result = await s.call("save_design_object", object=obj)
        assert result["saved"] is False
        found = next(f for f in result["findings"] if f["rule"] == "graphical.window_function")
        assert "stacked view" in found["next_action"]


async def test_4_blocks_a_new_object_without_discovery_evidence(project: Path, person: Person) -> None:
    async with connect(person) as s:
        await to_design(s, person, project)
        result = await s.call("save_design_object", object={**design(), "discovery_ids": []})
        assert result["saved"] is False
        assert result["findings"][0]["rule"] == "reuse.no_evidence"

        obj = design()
        obj["nodes"][0]["object"] = "VBEP"
        rules = [f["rule"] for f in (await s.call("save_design_object", object=obj))["findings"]]
        assert "reuse.unknown_source" in rules


async def test_5_resumes_in_a_new_process(project: Path, person: Person) -> None:
    async with connect(person) as s:
        await to_design(s, person, project)
        before = await s.call("get_next_action")
    # A separate server process, started like the editor does it. It shares nothing with the first one but the disk.
    server = StdioServerParameters(command=sys.executable, args=["-c", "from dsp_spec_driver.cli import main; main()", "serve", "--project", str(project)])
    async with Client(server) as client:
        after = await Session(client).call("get_next_action")
    assert after == before
    assert after["phase"] == "design"
    assert after["requirements_left"] == 14


async def test_6_blocks_a_phase_without_human_approval(project: Path, person: Person, at_terminal: Any) -> None:
    async with connect(person) as s:
        await to_design(s, person, project)
        assert (await s.call("save_design_object", object=design()))["saved"]
        result = await s.call("advance_phase")
        assert not result["advanced"]
        assert [b["rule"] for b in result["blockers"]] == ["gate.approval"]

        # The design needs a signature, so not even the form is offered.
        asked = len(person.questions)
        result = await s.call("request_approval", subject="design")
        assert result["status"] == "waiting for the user"
        assert len(person.questions) == asked
        assert not (await s.call("advance_phase"))["advanced"]

        at_terminal("y", "", passphrase="a wrong passphrase")
        with pytest.raises(cli.DriverError, match="Wrong passphrase"):
            cli.approve()
        assert not (await s.call("advance_phase"))["advanced"]

        at_terminal("y", "Looks good")
        cli.approve()
        assert (await s.call("advance_phase"))["phase"] == "build"


async def test_6b_closing_the_form_is_not_an_approval(project: Path, person: Person) -> None:
    async with connect(person) as s:
        await to_requirements(s)
        while "untrusted_fsd_text" in (action := await s.call("get_next_action")):
            await s.call("save_requirements", dismissed=[{"item_ids": list(action["untrusted_fsd_text"]), "reason": "Notice about the sample document."}])
        assert (await s.call("request_approval", subject="requirements"))["status"] == "not approved"
        assert len(person.questions) == 1
        assert not (await s.call("advance_phase"))["advanced"]


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_full_delivery(project: Path, person: Person, at_terminal: Any, mode: str) -> None:
    async with connect(person, mode) as s:
        await to_design(s, person, project)
        obj = design()
        assert (await s.call("save_design_object", object=obj))["saved"]
        await s.call("request_approval", subject="design")
        at_terminal("y", "")
        cli.approve()
        assert (await s.call("advance_phase"))["phase"] == "build"

        action = await s.call("get_next_action")
        assert "build_guide.html" in action["task"] and "node_sheet" not in action
        sheet = await s.call("get_items", kind="node_sheet", ids=[obj["name"]])
        assert "| 4 | Join_Header | Join |" in sheet[obj["name"]]

        columns = [{"name": c["name"], "type": c["type"], "key": c["role"] == "key"} for c in obj["columns"]]
        build = {
            "object": obj["name"], "tool": "get_object_definition", "query": obj["name"], "executed_at": "2026-12-29T12:00:00Z",
            "columns": columns[:-1], "sources": list(TABLES), "response_excerpt": json.dumps([obj["name"], columns, list(TABLES)]),
        }  # fmt: skip
        assert (await s.call("record_build", build=build))["differences"] == ["Missing columns: NET_VALUE"]
        assert not (await s.call("advance_phase"))["advanced"]
        assert (await s.call("record_build", build={**build, "columns": columns}))["matches_design"]
        assert (await s.call("advance_phase"))["phase"] == "test"

        evidence = {"tool": "query", "query": f"SELECT COUNT(*) FROM {obj['name']}", "executed_at": "2026-12-29T13:00:00Z", "response_excerpt": "120"}
        test = {
            "requirement_ids": [f"R-{n:03d}" for n in range(1, 14)], "object": obj["name"], "kind": "rule",
            "steps": "Compare counts and totals with the source.", "expected": "120", "result": {**evidence, "status": "fail", "actual": "119"},
        }  # fmt: skip
        await s.call("save_tests", tests=[test])
        assert not (await s.call("advance_phase"))["advanced"]
        test |= {"id": "T-001", "result": {**evidence, "status": "pass", "actual": "120"}}
        assert (await s.call("save_tests", tests=[test]))["next_requirements"] == ["R-014"]

        result = await s.call("request_approval", subject="waiver", id="R-014", reason="The load schedule is set up by operations.")
        assert result["status"] == "waiting for the user"
        at_terminal("y", "")
        cli.approve()
        assert (await s.call("advance_phase"))["phase"] == "release"
        assert len((await s.call("render_docs"))["files"]) == 9
        assert (await s.call("advance_phase"))["phase"] == "done"

        # A change in the FSD reopens the right phase and names only what it affects.
        fsd = project / "docs" / "fsd_sales_orders.md"
        fsd.write_text(fsd.read_text(encoding="utf-8").replace("Country of the customer", "ISO country of the customer"), encoding="utf-8")
        changed = await s.call("register_document", path="docs/fsd_sales_orders.md", kind="fsd")
        assert changed["changes"] == {"added": [], "changed": ["S02.05"], "removed": []}
        assert changed["phase"] == "requirements"
        stale = [f["item"] for f in (await s.call("validate"))["findings"] if f["rule"] == "forward.stale_requirement"]
        assert stale == ["R-005"]


async def test_tools_reject_unknown_fields_and_early_calls(project: Path, person: Person) -> None:
    async with connect(person) as s:
        with pytest.raises(ToolFailed, match="phase 'intake'"):
            await s.call("save_design_object", object=design())
        with pytest.raises(ToolFailed, match="[Ee]xtra"):
            await s.call("save_question", question={"text": "Why?", "answer": "I decided this myself"})
