"""Create a sample status report in the middle of a project.

    python examples/status_report.py     writes examples/status_report.html

The project, its objects and its dates are invented. The figures come from the real server code.
"""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent

from dsp_spec_driver import approvals, cli, service, workflow  # noqa: E402
from dsp_spec_driver import models as m  # noqa: E402
from dsp_spec_driver import store as store_module  # noqa: E402
from dsp_spec_driver.render.documents import render_report  # noqa: E402
from dsp_spec_driver.state import State  # noqa: E402
from dsp_spec_driver.store import Store  # noqa: E402

PASSPHRASE = "sample passphrase"
VIEWS: dict[str, tuple[str, str, list[str]]] = {  # source table -> view, business name, fields (the first is the key)
    "ORDERS": ("HL_F_ORDERS", "Sales Orders", ["Sales Order", "Order Date", "Customer", "Sales Office", "Order Type", "Currency", "Order Value",
                                                "Order Cost", "Discount", "Requested Date", "Payment Terms", "Rejection Reason", "Order Margin"]),
    "DELIVERIES": ("HL_F_DELIVERIES", "Deliveries", ["Delivery", "Delivery Date", "Planned Date", "Plant", "Carrier", "Delivered Quantity",
                                                      "Freight Cost", "Shipping Point", "Route"]),
    "INVOICES": ("HL_F_INVOICES", "Invoices", ["Invoice", "Invoice Date", "Payer", "Invoice Value", "Tax", "Due Date", "Cleared Value", "Company Code", "Open Value"]),
    "RETURNS": ("HL_F_RETURNS", "Returns", ["Return Order", "Return Date", "Return Reason", "Returned Quantity", "Credit Value", "Inspection Result"]),
}  # fmt: skip
CALCULATIONS = {
    "ORDERS": ("Order Margin", "Order margin is order value minus order cost.", "ORDER_VALUE - ORDER_COST"),
    "INVOICES": ("Open Value", "Open value is invoice value minus cleared value.", "INVOICE_VALUE - CLEARED_VALUE"),
}
NUMBERS = ("Value", "Cost", "Quantity", "Discount", "Tax", "Margin")
RULES = """
layers:
  - id: harmonization
    spaces: [SALES_DEV]
    reads_from: [source]
    source: {item: G1-S01.01, quote: Harmonization views read from source tables}
object_names:
  - id: fact
    type: graphical_view
    pattern: "HL_F_[A-Z0-9_]+"
    source: {item: G1-S01.02, quote: Fact views start with HL_F_}
"""


class Clock:
    """Replaces the clock of the store, so that the sample covers several weeks."""

    def __init__(self) -> None:
        self.time = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)

    def now(self, _: Any = None) -> datetime:
        self.time += timedelta(seconds=1)
        return self.time

    def next_day(self, days: int = 1) -> None:
        self.time = (self.time + timedelta(days=days)).replace(hour=9, minute=0, second=0)


def technical(name: str) -> str:
    return name.upper().replace(" ", "_")


def kind(name: str) -> str:
    return "Decimal(15,2)" if name.endswith(NUMBERS) else "Date" if name.endswith("Date") else "String(20)"


def specification() -> str:
    out = ["# Sales Performance\n"]
    for number, (_, title, fields) in enumerate(VIEWS.values(), 1):
        out.append(f"## {number}. {title}\n\n| Field | Type |\n|---|---|\n" + "".join(f"| {f} | {kind(f)} |\n" for f in fields))
    out.append("## 5. Calculations\n\n" + "".join(f"- {text}\n" for _, text, _ in CALCULATIONS.values()))
    out.append("## 6. Level of detail\n\n" + "".join(f"- {title}: one row per {fields[0].lower()}.\n" for _, title, fields in VIEWS.values()))
    out.append("## 7. Sources\n\n" + "".join(f"- {title} are read from table {table}.\n" for table, (_, title, _) in VIEWS.items()))
    out.append("## 8. Operations\n\n- The data is refreshed every night.\n- Returns older than the agreed period are left out.\n")
    out.append("## 9. Background\n\nThis report replaces the monthly spreadsheet of the sales team.\n")
    return "\n".join(out)


def save_requirements(store: Store) -> dict[str, dict[str, str]]:
    """Returns the requirement IDs of each source table by name."""
    state = State(store)
    ids: dict[str, dict[str, str]] = {t: {} for t in VIEWS}
    by_title = {s.title: s.id for s in state.sections if s.document_id == "FSD"}
    items = {title: [i for i in state.fsd_items.values() if i.section_id == sid] for title, sid in by_title.items()}

    def save(**data: Any) -> str:
        result = service.save_requirements(store, [m.RequirementIn.model_validate(data)], [], [])
        assert not result["rejected"], result
        return str(result["saved"][0])

    for n, (table, (_, title, fields)) in enumerate(VIEWS.items()):
        for f, item in zip(fields, items[title], strict=True):
            ids[table][f] = save(type="field", item_id=item.id, field_name=f, data_type=kind(f))
        grain, source = items["Level of detail"][n], items["Sources"][n]
        ids[table]["grain"] = save(type="grain", item_id=grain.id, statement=grain.text, quote=grain.text, grain_keys=[fields[0]])
        ids[table]["source"] = save(type="source", item_id=source.id, statement=source.text, quote=source.text, entity=title)
    for (table, (name, text, _)), item in zip(CALCULATIONS.items(), items["Calculations"], strict=True):
        ids[table][f"{name} rule"] = save(type="rule", item_id=item.id, statement=text, quote=text)
    refresh, period = items["Operations"]
    ids["ORDERS"]["refresh"] = save(type="nonfunctional", item_id=refresh.id, statement=refresh.text, quote=refresh.text)
    service.save_question(store, m.QuestionIn(text="How many months is the agreed period for returns?", affects=[period.id]))
    background = m.DismissedItems(item_ids=[i.id for i in items["Background"]], reason="Background only. It asks for nothing.")
    service.save_requirements(store, [], [background], [])
    return ids


def view(table: str, ids: dict[str, str], evidence: str) -> m.DesignObjectIn:
    name, title, fields = VIEWS[table]
    columns: list[dict[str, Any]] = [
        {"name": technical(f), "role": "key" if n == 0 else "measure" if f.endswith(NUMBERS) else "attribute", "mapped_to": [ids[f]]}
        for n, f in enumerate(fields)
    ]
    nodes: list[dict[str, Any]] = [{"type": "source", "name": "Source", "object": table}]
    if table in CALCULATIONS:
        column, _, expression = CALCULATIONS[table]
        nodes.append({"type": "calculated", "name": "Calculate", "input": "Source",
                      "columns": [{"name": technical(column), "type": "DECIMAL(15,2)", "expression": expression, "mapped_to": [ids[f"{column} rule"]]}]})  # fmt: skip
    return m.DesignObjectIn.model_validate({
        "name": name, "business_name": title, "type": "graphical_view", "space": "SALES_DEV", "layer": "harmonization", "semantic_usage": "fact",
        "justification": "No existing view holds these fields.", "discovery_ids": [evidence], "grain": f"One row per {fields[0].lower()}",
        "keys": [technical(fields[0])], "grain_mapped_to": [ids["grain"]], "other_requirements": [ids["refresh"]] if "refresh" in ids else [],
        "nodes": nodes, "columns": columns,
    })  # fmt: skip


def approve(store: Store, subject: m.Subject, target: str = "", reason: str = "") -> None:
    entry = approvals.request(store, State(store), subject, target, reason)
    approvals.grant(store, entry, "", PASSPHRASE)


def test(store: Store, table: str, ids: list[str], steps: str, passed: bool = True) -> None:
    name, actual = VIEWS[table][0], "0" if passed else "37"
    result = {"tool": "query", "query": f"SELECT COUNT(*) FROM {name}", "executed_at": store_module.now(), "response_excerpt": actual,
              "status": "pass" if passed else "fail", "actual": f"{actual} differences"}  # fmt: skip
    data = {"requirement_ids": ids, "object": name, "kind": "field", "steps": steps, "expected": "0 differences", "result": result}
    assert not service.save_tests(store, [m.TestIn.model_validate(data)])["rejected"]


def advance(store: Store) -> None:
    result = workflow.advance(store, State(store))
    assert result["advanced"], result


def play(store: Store, clock: Clock) -> None:
    """Three and a half weeks: two views tested, one test failed, one question open."""
    docs = store.project / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "fsd.md").write_text(specification(), encoding="utf-8")
    (docs / "naming.md").write_text("## 1. Rules\n\n- Harmonization views read from source tables.\n- Fact views start with HL_F_.\n", encoding="utf-8")
    service.register_document(store, "docs/fsd.md", "fsd")
    service.register_document(store, "docs/naming.md", "guideline")
    advance(store)
    clock.next_day()
    ids = save_requirements(store)
    clock.next_day(3)
    approvals.answer(store, "Q-001", "12 months", "in_chat")
    period = State(store).open_items[0]
    service.save_requirements(store, [m.RequirementIn.model_validate(
        {"type": "rule", "item_id": period.id, "statement": "Leave out returns older than 12 months.", "quote": period.text})], [], [])  # fmt: skip
    approve(store, "requirements")
    advance(store)
    clock.next_day()
    for table, (_, _, fields) in VIEWS.items():
        found = {"name": table, "space": "SALES_DEV", "type": "local table", "verdict": "reuse",
                 "columns": [{"name": technical(f), "type": "DECIMAL(15,2)" if f.endswith(NUMBERS) else "DATE" if f.endswith("Date") else "NVARCHAR(20)", "key": n == 0}
                             for n, f in enumerate(fields) if f != CALCULATIONS.get(table, ("",))[0]]}  # fmt: skip
        service.record_discovery(store, m.DiscoveryIn.model_validate({
            "requirement_ids": [ids[table]["source"]], "tool": "get_object", "query": table, "executed_at": store_module.now(),
            "response_excerpt": str(found), "objects": [found]}))  # fmt: skip
    advance(store)
    (store.project / ".dsp-spec" / "rules.yaml").write_text(RULES, encoding="utf-8")
    approve(store, "rules")
    age = next(r.id for r in State(store).requirements.values() if r.statement.startswith("Leave out returns"))
    for n, table in enumerate(VIEWS, 1):
        clock.next_day()
        obj = view(table, ids[table], f"E-{n:03d}")
        if table == "RETURNS":
            keep = {"type": "filter", "name": "Recent", "input": "Source", "expression": "RETURN_DATE >= ADD_MONTHS(CURRENT_DATE, -12)", "mapped_to": [age]}
            obj = m.DesignObjectIn.model_validate({**obj.model_dump(), "nodes": [obj.nodes[0].model_dump(), keep]})
        result = service.save_design_object(store, obj, None, None)
        assert result["saved"], result
    clock.next_day(3)
    approve(store, "design")
    advance(store)
    for table in ("ORDERS", "DELIVERIES", "INVOICES", "RETURNS"):
        clock.next_day(2)
        d = State(store).designs[VIEWS[table][0]]
        columns = [{"name": c.name, "type": c.type, "key": c.role == "key"} for c in d.columns]
        for sent in ([columns[:-1], columns] if table == "DELIVERIES" else [columns]):
            service.record_build(store, m.BuildIn.model_validate({
                "object": d.name, "tool": "get_object", "query": d.name, "executed_at": store_module.now(), "columns": sent, "sources": [table],
                "response_excerpt": f"{d.name} {table} {sent}"}))  # fmt: skip
    advance(store)
    render_report(State(store))
    clock.next_day()
    test(store, "ORDERS", [i for n, i in ids["ORDERS"].items() if n != "refresh"], "Compare every field and the row count with the source table.")
    approve(store, "waiver", ids["ORDERS"]["refresh"], "The nightly refresh is monitored by operations.")
    clock.next_day()
    test(store, "DELIVERIES", list(ids["DELIVERIES"].values()), "Compare every field and the row count with the source table.")
    test(store, "INVOICES", [ids["INVOICES"]["Open Value"], ids["INVOICES"]["Open Value rule"]], "Compare the open value with the values in the source table.", passed=False)
    service.save_question(store, m.QuestionIn(text="Are cancelled invoices part of the open value?", affects=[ids["INVOICES"]["Open Value rule"]], blocking=False))
    clock.next_day()


@contextmanager
def sample_project(folder: Path) -> Iterator[tuple[Store, Clock]]:
    """A new project with a simulated clock and without a terminal. Restores everything afterwards."""
    clock = Clock()
    saved = store_module.datetime, cli._need_terminal, cli.getpass.getpass, cli.getpass.getuser, dict(os.environ)
    store_module.datetime = clock  # type: ignore[assignment]
    cli._need_terminal = lambda: None
    cli.getpass.getpass = lambda *_: PASSPHRASE  # type: ignore[assignment]
    cli.getpass.getuser = lambda: "sample.user"
    os.environ["DSP_SPEC_KEY_DIR"] = str(folder / "keys")
    try:
        cli.init(folder / "project", "Sales Performance", "datasphere", "design,waiver")
        store = Store(folder / "project")
        try:
            yield store, clock
        finally:
            store.close()
    finally:
        store_module.datetime, cli._need_terminal, cli.getpass.getpass, cli.getpass.getuser = saved[:4]  # type: ignore[misc]
        os.environ.clear()
        os.environ.update(saved[4])


def main() -> None:
    with tempfile.TemporaryDirectory() as folder, sample_project(Path(folder)) as (store, clock):
        play(store, clock)
        page = store.project / render_report(State(store))
        text = page.read_text(encoding="utf-8").replace('href="solution_diagram.html"', 'href="sales_orders/docs/dsp/solution_diagram.html"')
        (ROOT / "examples" / "status_report.html").write_text(text, encoding="utf-8", newline="\n")
    print("Written: examples/status_report.html", file=sys.stderr)


if __name__ == "__main__":
    main()
