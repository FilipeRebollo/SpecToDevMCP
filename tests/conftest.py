"""A sample project that tests drive through the real MCP client."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp_types import ElicitResult

from dsp_spec_driver import cli
from dsp_spec_driver import server as server_module
from dsp_spec_driver.store import Store

SAMPLES = Path(__file__).parent.parent / "samples"
PASSPHRASE = "correct horse battery"


class Person:
    """Plays the user: answers forms in chat and runs the approve command."""

    def __init__(self) -> None:
        self.answers: list[dict[str, Any]] = []
        self.questions: list[str] = []

    async def __call__(self, context: Any, params: Any) -> ElicitResult:
        self.questions.append(params.message)
        if not self.answers:
            return ElicitResult(action="cancel")
        return ElicitResult(action="accept", content=self.answers.pop(0))


class Session:
    def __init__(self, client: Client) -> None:
        self.client = client

    async def call(self, tool: str, **arguments: Any) -> Any:
        result = await self.client.call_tool(tool, arguments)
        text = result.content[0].text  # type: ignore[union-attr]
        if result.is_error:
            raise ToolFailed(text)
        return json.loads(text)


class ToolFailed(Exception):
    pass


@pytest.fixture
def at_terminal(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Pretend that a person is typing at a terminal."""

    def prepare(*lines: str, passphrase: str = PASSPHRASE) -> None:
        typed = list(lines)
        monkeypatch.setattr(cli, "_need_terminal", lambda: None)
        monkeypatch.setattr("getpass.getpass", lambda *_: passphrase)
        monkeypatch.setattr("builtins.input", lambda *_: typed.pop(0) if typed else "")

    return prepare


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at_terminal: Callable[..., None]) -> Path:
    folder = tmp_path / "sales"
    (folder / "docs").mkdir(parents=True)
    shutil.copy(SAMPLES / "fsd_sales_orders.md", folder / "docs")
    shutil.copy(SAMPLES / "guidelines_sample.md", folder / "docs")
    monkeypatch.setenv("DSP_SPEC_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("DSP_SPEC_PROJECT", str(folder))
    at_terminal()
    cli.init(folder, "Sales Orders", "datasphere", "design,waiver")
    return folder


@pytest.fixture
def store(project: Path) -> Iterator[Store]:
    s = Store(project)
    yield s
    s.close()


@pytest.fixture
def person() -> Person:
    return Person()


@asynccontextmanager
async def connect(person: Person | None, mode: str = "auto") -> Any:
    async with Client(server_module.mcp, elicitation_callback=person, mode=mode) as client:  # type: ignore[arg-type]
        yield Session(client)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# --- sample content ---------------------------------------------------------------------------------------

FIELDS = {
    "Sales Order": ("S02.01", "Char(10)"), "Order Item": ("S02.02", "Char(6)"), "Order Date": ("S02.03", "Date"),
    "Customer": ("S02.04", "Char(10)"), "Customer Country": ("S02.05", "Char(3)"), "Quantity": ("S02.06", "Decimal(15,3)"),
    "Net Value": ("S02.07", "Decimal(15,2)"),
}  # fmt: skip


def requirement_inputs() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [
        {"type": "field", "statement": f"Show {name}.", "item_id": item, "quote": f"Field: {name}", "field_name": name, "data_type": kind}
        for name, (item, kind) in FIELDS.items()
    ]
    out += [
        {"type": "rule", "statement": "Net value is quantity times net price.", "item_id": "S03.01", "quote": "quantity multiplied by net price"},
        {"type": "filter", "statement": "Leave out rejected items.", "item_id": "S03.02", "quote": "Rejected order items are excluded"},
        {"type": "grain", "statement": "One row per order and item.", "item_id": "S04.01", "quote": "one row per sales order and order item", "grain_keys": ["Sales Order", "Order Item"]},
        {"type": "source", "statement": "Read order headers.", "item_id": "S05.01", "quote": "Sales order header", "entity": "Sales order header"},
        {"type": "source", "statement": "Read order items.", "item_id": "S05.02", "quote": "Sales order item", "entity": "Sales order item"},
        {"type": "source", "statement": "Read customers.", "item_id": "S05.03", "quote": "Customer master", "entity": "Customer master"},
        {"type": "nonfunctional", "statement": "Refresh daily before 07:00.", "item_id": "S06.01", "quote": "refreshed once per day before 07:00"},
    ]
    return out


TABLES: dict[str, list[tuple[str, str, bool]]] = {
    "VBAK": [("VBELN", "NVARCHAR(10)", True), ("ERDAT", "DATE", False), ("KUNNR", "NVARCHAR(10)", False)],
    "VBAP": [("VBELN", "NVARCHAR(10)", True), ("POSNR", "NVARCHAR(6)", True), ("KWMENG", "DECIMAL(15,3)", False),
             ("NETPR", "DECIMAL(11,2)", False), ("ABGRU", "NVARCHAR(2)", False)],
    "KNA1": [("KUNNR", "NVARCHAR(10)", True), ("NAME1", "NVARCHAR(35)", False), ("LAND1", "NVARCHAR(3)", False)],
}  # fmt: skip


def discovery(table: str, requirement: str) -> dict[str, Any]:
    columns = [{"name": n, "type": t, "key": k} for n, t, k in TABLES[table]]
    return {
        "requirement_ids": [requirement], "tool": "get_object_definition", "query": json.dumps({"name": table}),
        "executed_at": "2026-12-29T10:00:00Z", "response_excerpt": json.dumps({"name": table, "columns": columns}),
        "objects": [{"name": table, "space": "SALES_DEV", "type": "local table", "columns": columns, "verdict": "reuse"}],
    }  # fmt: skip


def design() -> dict[str, Any]:
    """Expects requirements R-001 to R-014 in the order of requirement_inputs()."""

    def column(name: str, business: str, kind: str, role: str, ref: str) -> dict[str, Any]:
        return {"name": name, "business_name": business, "type": kind, "role": role, "mapped_to": [ref]}

    return {
        "name": "HL_F_SALES_ORDER_ITEMS", "business_name": "Sales Order Items", "type": "graphical_view", "space": "SALES_DEV",
        "layer": "harmonization", "semantic_usage": "fact", "justification": "No existing view holds the net value per order item.",
        "discovery_ids": ["E-001", "E-002", "E-003"], "grain": "One row per sales order and order item",
        "keys": ["SALES_ORDER", "ORDER_ITEM"], "grain_mapped_to": ["R-010"], "other_requirements": ["R-014"],
        "nodes": [
            {"type": "source", "name": "Items", "object": "VBAP"},
            {"type": "filter", "name": "Not_Rejected", "input": "Items", "expression": "ABGRU IS NULL OR ABGRU = ''", "mapped_to": ["R-009"]},
            {"type": "source", "name": "Header", "object": "VBAK"},
            {"type": "join", "name": "Join_Header", "left": "Not_Rejected", "right": "Header", "join_type": "inner",
             "on": [{"left": "VBELN", "right": "VBELN"}], "cardinality": "MANY TO ONE"},
            {"type": "source", "name": "Customer", "object": "KNA1"},
            {"type": "join", "name": "Join_Customer", "left": "Join_Header", "right": "Customer", "join_type": "left",
             "on": [{"left": "KUNNR", "right": "KUNNR"}], "cardinality": "MANY TO ONE"},
            {"type": "calculated", "name": "Net_Value", "input": "Join_Customer",
             "columns": [{"name": "NET_VALUE", "type": "DECIMAL(15,2)", "expression": "KWMENG * NETPR", "mapped_to": ["R-008"]}]},
            {"type": "projection", "name": "Fields", "input": "Net_Value", "columns": [
                {"column": "VBELN", "rename_to": "SALES_ORDER"}, {"column": "POSNR", "rename_to": "ORDER_ITEM"},
                {"column": "ERDAT", "rename_to": "ORDER_DATE"}, {"column": "KUNNR", "rename_to": "CUSTOMER"},
                {"column": "LAND1", "rename_to": "CUSTOMER_COUNTRY"}, {"column": "KWMENG", "rename_to": "QUANTITY"},
                {"column": "NET_VALUE"}]},
        ],
        "columns": [
            column("SALES_ORDER", "Sales Order", "NVARCHAR(10)", "key", "R-001"), column("ORDER_ITEM", "Order Item", "NVARCHAR(6)", "key", "R-002"),
            column("ORDER_DATE", "Order Date", "DATE", "attribute", "R-003"), column("CUSTOMER", "Customer", "NVARCHAR(10)", "attribute", "R-004"),
            column("CUSTOMER_COUNTRY", "Customer Country", "NVARCHAR(3)", "attribute", "R-005"),
            column("QUANTITY", "Quantity", "DECIMAL(15,3)", "measure", "R-006"), column("NET_VALUE", "Net Value", "DECIMAL(15,2)", "measure", "R-007"),
        ],
    }  # fmt: skip


RULES = """
sample: true
layers:
  - id: harmonization
    spaces: [SALES_DEV]
    reads_from: [source, harmonization]
    source: {item: G1-S01.01, quote: harmonization layer cleans and combines source data}
  - id: reporting
    spaces: [SALES_DEV]
    reads_from: [harmonization]
    source: {item: G1-S01.03, quote: Reporting objects read from the harmonization layer}
object_names:
  - id: fact_view
    type: graphical_view
    semantic_usage: fact
    pattern: "HL_F_[A-Z0-9_]+"
    example: HL_F_SALES
    source: {item: G1-S02.01, quote: start with HL_F_}
  - id: analytic_model
    type: analytic_model
    pattern: "RL_AM_[A-Z0-9_]+"
    source: {item: G1-S02.02, quote: Analytic models start with RL_AM_}
column_names:
  - id: capitals
    pattern: "[A-Z0-9_]+"
    source: {item: G1-S03.01, quote: "capital letters, digits and underscores"}
not_checkable:
  - guideline: The reporting layer holds analytic models only.
    source: {item: G1-S01.02, quote: reporting layer holds analytic models only}
  - guideline: Business names are clear.
    source: {item: G1-S04.01, quote: Business names are clear}
"""


async def to_requirements(s: Session) -> None:
    await s.call("register_document", path="docs/fsd_sales_orders.md", kind="fsd")
    await s.call("register_document", path="docs/guidelines_sample.md", kind="guideline")
    assert (await s.call("advance_phase"))["advanced"]
    await s.call(
        "save_requirements", requirements=requirement_inputs(),
        dismissed=[{"item_ids": ["S01.01"], "reason": "Describes the purpose only; the fields are listed in section 2."}],
    )  # fmt: skip


async def to_design(s: Session, person: Person, project: Path) -> None:
    await to_requirements(s)
    open_items = (await s.call("get_status"))["fsd_items"]["open"]
    if open_items:  # the sample notice in the preamble
        items = (await s.call("get_next_action"))["untrusted_fsd_text"]
        await s.call("save_requirements", dismissed=[{"item_ids": list(items), "reason": "Notice about the sample document."}])
    person.answers.append({"decision": "approve", "comment": ""})
    assert (await s.call("request_approval", subject="requirements"))["status"] == "approved"
    assert (await s.call("advance_phase"))["advanced"]
    for table, requirement in (("VBAK", "R-011"), ("VBAP", "R-012"), ("KNA1", "R-013")):
        await s.call("record_discovery", evidence=discovery(table, requirement))
    assert (await s.call("advance_phase"))["advanced"]
    (project / ".dsp-spec" / "rules.yaml").write_text(RULES, encoding="utf-8")
    person.answers.append({"decision": "approve", "comment": ""})
    assert (await s.call("request_approval", subject="rules"))["status"] == "approved"
