"""Every validator with passing and failing cases. Each failing case changes one thing in a valid project."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest
from conftest import RULES, design, discovery, requirement_inputs

from dsp_spec_driver import approvals, service
from dsp_spec_driver import models as m
from dsp_spec_driver.documents import register
from dsp_spec_driver.models import Finding
from dsp_spec_driver.state import State
from dsp_spec_driver.store import Store, digest
from dsp_spec_driver.validators import backward, forward, grain, graphical, naming, platform, reuse, simplicity

Change = Callable[[dict[str, Any]], None]


@pytest.fixture
def valid(store: Store) -> Store:
    register(store, "docs/fsd_sales_orders.md", "fsd")
    register(store, "docs/guidelines_sample.md", "guideline")
    store.set_setting("phase", "requirements")
    service.save_requirements(store, [m.RequirementIn(**r) for r in requirement_inputs()], [], [])
    items = [i.id for i in State(store).open_items]
    service.save_requirements(store, [], [m.DismissedItems(item_ids=items, reason="Describes the purpose only.")], [])
    for n, (table, requirement) in enumerate((("VBAK", "R-011"), ("VBAP", "R-012"), ("KNA1", "R-013")), 1):
        store.put(m.Discovery(id=f"E-{n:03d}", status="captured", **discovery(table, requirement)))
    (store.project / ".dsp-spec" / "rules.yaml").write_text(RULES, encoding="utf-8")
    approvals.grant(store, approvals.request(store, State(store), "rules", "", ""), "")
    put(store, design())
    return store


def put(store: Store, obj: dict[str, Any]) -> None:
    parsed = m.DesignObjectIn(**obj)
    refs = {r for _, _, ids in forward.references(parsed) for r in ids}
    state = State(store)
    store.put(m.DesignObject(**parsed.model_dump(), based_on={r: state.ref_hash(r) for r in refs}))


def changed(store: Store, change: Change) -> State:
    obj = deepcopy(design())
    change(obj)
    put(store, obj)
    return State(store)


def rules(findings: list[Finding], severity: str = "error") -> set[str]:
    return {f.rule for f in findings if f.severity == severity}


def node(obj: dict[str, Any], name: str) -> dict[str, Any]:
    return next(n for n in obj["nodes"] if n["name"] == name)


def column(obj: dict[str, Any], name: str) -> dict[str, Any]:
    return next(c for c in obj["columns"] if c["name"] == name)


def test_a_valid_project_passes(valid: Store) -> None:
    state = State(valid)
    assert forward.check_requirements(state) == []
    assert reuse.check_discovery(state) == []
    for check in (forward.check_design, backward.check, graphical.check, grain.check, naming.check, reuse.check, simplicity.check, platform.check):
        assert rules(check(state)) == set(), check.__module__


# --- 1. forward ---


def test_forward_finds_open_and_stale_items(valid: Store) -> None:
    valid.delete(m.Requirement, "R-006")
    assert rules(forward.check_requirements(State(valid))) == {"forward.open_item"}
    item = valid.get(m.Item, "S02.07")
    assert item
    valid.put(item.model_copy(update={"text": "Field: Net Value | Description: Gross"}))
    assert "forward.stale_requirement" in rules(forward.check_requirements(State(valid)))


def test_forward_needs_a_test_or_waiver_for_each_requirement(valid: Store) -> None:
    state = State(valid)
    assert len(forward.untested(state)) == 14
    everything = list(state.requirements)
    based_on = {r: state.ref_hash(r) for r in everything} | {design()["name"]: digest(state.designs[design()["name"]])}
    evidence = {"tool": "query", "query": "SELECT 1", "executed_at": "now", "response_excerpt": "1"}
    test = m.Test(
        id="T-001", requirement_ids=everything, object=design()["name"], kind="rule", steps="s", expected="1", based_on=based_on,
        result=m.TestResultIn(status="pass", actual="1", **evidence),
    )  # fmt: skip
    valid.put(test)
    assert forward.check_tests(State(valid)) == []
    put(valid, {**design(), "business_name": "Changed"})
    assert "forward.stale_test" in rules(forward.check_tests(State(valid)))


def test_forward_notices_a_field_that_stops_halfway(valid: Store) -> None:
    top = deepcopy(design())
    top.update(name="HL_F_TOP", nodes=[{"type": "source", "name": "Base", "object": "HL_F_SALES_ORDER_ITEMS"}])
    top["columns"] = [c for c in top["columns"] if c["name"] != "ORDER_DATE"]
    put(valid, top)
    assert "forward.field_lost" in rules(forward.check_design(State(valid)))


# --- 2. backward ---


def _expose_technical(o: dict[str, Any]) -> None:
    column(o, "CUSTOMER").update(role="technical", mapped_to=[])


BACKWARD: list[tuple[str, Change]] = [
    ("backward.unmapped_column", lambda o: column(o, "ORDER_DATE").update(mapped_to=[])),
    ("backward.unmapped_filter", lambda o: node(o, "Not_Rejected").update(mapped_to=[])),
    ("backward.unmapped_calculation", lambda o: node(o, "Net_Value")["columns"][0].update(mapped_to=[])),
    ("backward.unmapped_association", lambda o: o.update(associations=[{"name": "Text", "target": "KNA1", "kind": "text", "on": [{"left": "CUSTOMER", "right": "KUNNR"}]}])),
    ("backward.unmapped_parameter", lambda o: o.update(parameters=[{"name": "IP_DATE", "type": "DATE"}])),
    ("backward.unmapped_setting", lambda o: o.update(persisted=True)),
    ("backward.unknown_reference", lambda o: column(o, "ORDER_DATE").update(mapped_to=["R-999"])),
    ("backward.wrong_reference", lambda o: column(o, "ORDER_DATE").update(mapped_to=["R-009"])),
    ("backward.duplicate_mapping", lambda o: column(o, "ORDER_DATE").update(mapped_to=["R-004"])),
    ("backward.technical_exposed", _expose_technical),
    ("backward.hidden_column", lambda o: column(o, "ORDER_DATE").update(exposed=False)),
]


@pytest.mark.parametrize(("rule", "change"), BACKWARD, ids=[r for r, _ in BACKWARD])
def test_backward_rejects(valid: Store, rule: str, change: Change) -> None:
    assert rule in rules(backward.check(changed(valid, change)))


def test_backward_allows_hidden_technical_columns(valid: Store) -> None:
    def hide(o: dict[str, Any]) -> None:
        column(o, "CUSTOMER").update(role="technical", exposed=False, mapped_to=[])

    assert backward.check(changed(valid, hide)) == []


def test_backward_accepts_an_extra_column_only_after_approval(valid: Store) -> None:
    def label(o: dict[str, Any]) -> None:
        node(o, "Fields")["columns"].append({"column": "NAME1"})
        o["columns"].append({"name": "NAME1", "business_name": "Name", "type": "NVARCHAR(35)", "role": "attribute", "mapped_to": ["D-001"]})

    service.save_decision(valid, m.DecisionIn(context="c", options=["yes", "no"], choice="yes", reason="r", allows=["column:HL_F_SALES_ORDER_ITEMS.NAME1"]))
    assert "backward.unmapped_column" in rules(backward.check(changed(valid, label)))
    approvals.grant(valid, approvals.request(valid, State(valid), "decision", "D-001", ""), "")
    assert backward.check(State(valid)) == []


# --- 3. graphical view ---


def _expression(text: str) -> Change:
    return lambda o: node(o, "Net_Value")["columns"][0].update(expression=text)


def _condition(text: str) -> Change:
    return lambda o: node(o, "Not_Rejected").update(expression=text)


def _average(o: dict[str, Any]) -> None:
    o["nodes"].append({"type": "aggregation", "name": "Agg", "input": "Fields", "group_by": ["SALES_ORDER"], "aggregations": [{"column": "QUANTITY", "function": "AVG"}]})


def _aggregate_text(o: dict[str, Any]) -> None:
    o["nodes"].append({"type": "aggregation", "name": "Agg", "input": "Fields", "group_by": ["SALES_ORDER"], "aggregations": [{"column": "CUSTOMER", "function": "MAX"}]})


def _second_filter(o: dict[str, Any]) -> None:
    o["nodes"].insert(2, {"type": "filter", "name": "Again", "input": "Not_Rejected", "expression": "KWMENG > 0", "mapped_to": ["R-009"]})
    node(o, "Join_Header")["left"] = "Again"


def _join_after_union(o: dict[str, Any]) -> None:
    same = {c: c for c in ("VBELN", "POSNR", "KWMENG", "NETPR")}
    o["nodes"][2:2] = [
        {"type": "source", "name": "Items2", "object": "VBAP"},
        {"type": "union", "name": "Both", "inputs": [{"node": "Not_Rejected", "columns": same}, {"node": "Items2", "columns": same}]},
    ]
    node(o, "Join_Header")["left"] = "Both"


GRAPHICAL: list[tuple[str, Change]] = [
    ("graphical.window_function", _expression("ROW_NUMBER() OVER (PARTITION BY VBELN ORDER BY POSNR)")),
    ("graphical.window_function", _condition("RANK() OVER (ORDER BY POSNR) = 1")),
    ("graphical.subquery", _condition("VBELN IN (SELECT VBELN FROM VBAK)")),
    ("graphical.subquery", _expression("WITH x AS (SELECT 1) SELECT 2")),
    ("graphical.sqlscript", _expression("BEGIN KWMENG END")),
    ("graphical.function", _expression("REPLACE_REGEXPR('a' , VBELN)")),
    ("graphical.function", _expression("MY_FUNCTION(KWMENG)")),
    ("graphical.aggregate", _expression("SUM(KWMENG)")),
    ("graphical.aggregation", _average),
    ("graphical.aggregation", _aggregate_text),
    ("graphical.unknown_column", _expression("KWMENG * PRICE")),
    ("graphical.unknown_parameter", _expression("KWMENG * :IP_RATE")),
    ("graphical.syntax", _expression("(KWMENG * NETPR")),
    ("graphical.one_per_source", _second_filter),
    ("graphical.after_union", _join_after_union),
    ("graphical.cross_join", lambda o: node(o, "Join_Customer").update(join_type="cross", on=[])),
    ("graphical.join_condition", lambda o: node(o, "Join_Customer").update(on=[])),
    ("graphical.missing_output", lambda o: node(o, "Fields")["columns"].pop()),
    ("graphical.unused_parameter", lambda o: o.update(parameters=[{"name": "IP_X", "type": "DATE"}])),
    ("graphical.unused_node", lambda o: o["nodes"].insert(0, {"type": "source", "name": "Spare", "object": "KNA1"})),
    ("graphical.node_order", lambda o: o["nodes"].reverse()),
]


@pytest.mark.parametrize(("rule", "change"), GRAPHICAL, ids=[f"{n}-{r}" for n, (r, _) in enumerate(GRAPHICAL)])
def test_graphical_rejects(valid: Store, rule: str, change: Change) -> None:
    assert rule in rules(graphical.check(changed(valid, change)))


@pytest.mark.parametrize(
    "text",
    [
        "KWMENG * NETPR",
        "CASE WHEN ABGRU IS NULL THEN KWMENG * NETPR ELSE 0 END",
        'ROUND("KWMENG" * COALESCE(NETPR, 0), 2)',
        "CAST(KWMENG AS DECIMAL(15,2)) * NETPR",
        "NDIV0(NETPR, KWMENG) + MONTH(CURRENT_DATE)",
    ],
)
def test_graphical_accepts(valid: Store, text: str) -> None:
    assert graphical.check(changed(valid, _expression(text))) == []


def test_graphical_allows_a_window_function_only_after_approval(valid: Store) -> None:
    change = _expression("SUM(KWMENG) OVER (PARTITION BY VBELN)")
    decision = m.DecisionIn(context="c", options=["a", "b"], choice="a", reason="r", allows=["window_function:HL_F_SALES_ORDER_ITEMS.NET_VALUE"])
    service.save_decision(valid, decision)
    assert "graphical.window_function" in rules(graphical.check(changed(valid, change)))
    approvals.grant(valid, approvals.request(valid, State(valid), "decision", "D-001", ""), "")
    assert graphical.check(State(valid)) == []


# --- 4. grain ---


def _header_as_base(o: dict[str, Any]) -> None:
    """Join items to headers the wrong way round, then use a header value as a measure."""
    node(o, "Join_Header").update(left="Not_Rejected", right="Header", cardinality="MANY TO MANY")


def _sum_repeated(o: dict[str, Any]) -> None:
    o["nodes"][2]["object"] = "HEAD_TOTAL"
    node(o, "Net_Value")["columns"][0]["expression"] = "TOTAL"


GRAIN: list[tuple[str, Change]] = [
    ("grain.no_keys", lambda o: o.update(keys=[])),
    ("grain.key_missing", lambda o: o.update(keys=["SALES_ORDER", "ORDER_ITEM", "PLANT"])),
    ("grain.keys_not_unique", lambda o: (o.update(keys=["SALES_ORDER"]), column(o, "ORDER_ITEM").update(role="attribute"))),
    ("grain.wrong_level", lambda o: (o.update(keys=["SALES_ORDER"]), column(o, "ORDER_ITEM").update(role="attribute"))),
    ("grain.key_role", lambda o: column(o, "ORDER_ITEM").update(role="attribute")),
    ("grain.cardinality", lambda o: node(o, "Join_Header").update(cardinality="ONE TO ONE")),
    ("grain.cardinality", lambda o: node(o, "Join_Customer").update(on=[{"left": "KUNNR", "right": "LAND1"}])),
    ("grain.many_to_many", lambda o: node(o, "Join_Customer").update(on=[{"left": "KUNNR", "right": "LAND1"}], cardinality="MANY TO MANY")),
    ("grain.repeated_measure", lambda o: node(o, "Join_Customer").update(on=[{"left": "KUNNR", "right": "LAND1"}], cardinality="MANY TO MANY")),
    ("grain.type", lambda o: column(o, "ORDER_DATE").update(type="NVARCHAR(8)")),
    ("grain.measure_type", lambda o: column(o, "CUSTOMER").update(role="measure")),
]


@pytest.mark.parametrize(("rule", "change"), GRAIN, ids=[f"{n}-{r}" for n, (r, _) in enumerate(GRAIN)])
def test_grain_rejects(valid: Store, rule: str, change: Change) -> None:
    assert rule in rules(grain.check(changed(valid, change)))


def test_grain_finds_a_header_total_repeated_per_item(valid: Store) -> None:
    head = discovery("VBAK", "R-011")
    head["objects"][0]["name"] = "HEAD_TOTAL"
    head["objects"][0]["columns"].append({"name": "TOTAL", "type": "DECIMAL(15,2)"})
    valid.put(m.Discovery(id="E-004", status="captured", **head))
    assert "grain.repeated_measure" in rules(grain.check(changed(valid, _sum_repeated)))


def test_grain_accepts_an_aggregation_to_the_declared_level(valid: Store) -> None:
    def total(o: dict[str, Any]) -> None:
        o["nodes"].append({
            "type": "aggregation", "name": "Per_Order", "input": "Fields", "group_by": ["SALES_ORDER", "ORDER_DATE", "CUSTOMER", "CUSTOMER_COUNTRY"],
            "aggregations": [{"column": "QUANTITY", "function": "SUM"}, {"column": "NET_VALUE", "function": "SUM"}],
        })  # fmt: skip
        o["columns"] = [c for c in o["columns"] if c["name"] != "ORDER_ITEM"]
        for name in ("ORDER_DATE", "CUSTOMER", "CUSTOMER_COUNTRY"):
            column(o, name)["role"] = "key"
        o.update(keys=["SALES_ORDER", "ORDER_DATE", "CUSTOMER", "CUSTOMER_COUNTRY"], grain_mapped_to=[])

    assert grain.check(changed(valid, total)) == []


# --- 5. naming and architecture ---


NAMING: list[tuple[str, Change]] = [
    ("naming.fact_view", lambda o: o.update(name="SalesOrders")),
    ("naming.sap", lambda o: column(o, "ORDER_DATE").update(name="ORDER-DATE")),
    ("naming.capitals", lambda o: column(o, "ORDER_DATE").update(name="OrderDate")),
    ("architecture.layer", lambda o: o.update(layer="gold")),
    ("architecture.space", lambda o: o.update(space="HR")),
    ("architecture.reads_from", lambda o: o.update(layer="reporting")),
]


@pytest.mark.parametrize(("rule", "change"), NAMING, ids=[r for r, _ in NAMING])
def test_naming_rejects(valid: Store, rule: str, change: Change) -> None:
    valid.delete(m.DesignObject, design()["name"])
    assert rule in rules(naming.check(changed(valid, change)))


def test_rules_must_quote_a_guideline_and_be_approved(valid: Store) -> None:
    path = valid.project / ".dsp-spec" / "rules.yaml"
    path.write_text(RULES.replace("quote: start with HL_F_", "quote: always start with Z_"), encoding="utf-8")
    assert {"rules.source", "rules.not_approved"} <= rules(naming.check(State(valid)))
    path.write_text(RULES.replace("not_checkable:", "unknown_key:"), encoding="utf-8")
    assert rules(naming.check(State(valid))) == {"rules.invalid"}
    path.unlink()
    assert rules(naming.check(State(valid))) == {"rules.missing"}


def test_unused_guidelines_are_listed(valid: Store) -> None:
    path = valid.project / ".dsp-spec" / "rules.yaml"
    path.write_text(RULES[: RULES.index("not_checkable")], encoding="utf-8")
    assert "rules.unused_guideline" in rules(naming.check(State(valid)), "warning")


# --- 6. reuse ---


def test_reuse_rejects_missing_evidence(valid: Store) -> None:
    assert "reuse.no_evidence" in rules(reuse.check(changed(valid, lambda o: o.update(discovery_ids=[]))))
    assert "reuse.no_evidence" in rules(reuse.check(changed(valid, lambda o: o.update(discovery_ids=["E-999"]))))
    assert "reuse.unknown_source" in rules(reuse.check(changed(valid, lambda o: o["nodes"][0].update(object="MARA"))))
    valid.delete(m.Discovery, "E-003")
    assert "reuse.not_searched" in rules(reuse.check_discovery(State(valid)))


def test_reuse_needs_a_reason_for_rejected_candidates(valid: Store) -> None:
    other = discovery("KNA1", "R-013")
    other["objects"][0].update(name="V_CUSTOMER", verdict="rejected")
    valid.put(m.Discovery(id="E-009", status="captured", **other))
    assert "reuse.no_reason" in rules(reuse.check(State(valid)))
    other["objects"][0]["reason"] = "Holds active customers only."
    valid.put(m.Discovery(id="E-009", status="captured", **other))
    assert reuse.check(State(valid)) == []


def test_reuse_warns_about_evidence_no_hook_has_seen(valid: Store) -> None:
    valid.put(m.Discovery(id="E-003", status="claimed", **discovery("KNA1", "R-013")))
    assert rules(reuse.check(State(valid)), "warning") == {"reuse.claimed"}


# --- 7. simplicity ---


def test_simplicity_warns(valid: Store) -> None:
    copy = deepcopy(design())
    copy.update(name="HL_F_COPY")
    put(valid, copy)
    assert "simplicity.duplicate_logic" in rules(simplicity.check(State(valid)), "warning")

    top = deepcopy(design())
    top.update(name="HL_F_COPY", semantic_usage="relational_dataset", nodes=[{"type": "source", "name": "Base", "object": "HL_F_SALES_ORDER_ITEMS"}])
    put(valid, top)
    assert {"simplicity.pass_through", "simplicity.extra_layer"} <= rules(simplicity.check(State(valid)), "warning")


def test_simplicity_finds_a_join_that_adds_nothing(valid: Store) -> None:
    def forget(o: dict[str, Any]) -> None:
        node(o, "Fields")["columns"] = [c for c in node(o, "Fields")["columns"] if c["column"] != "LAND1"]
        o["columns"] = [c for c in o["columns"] if c["name"] != "CUSTOMER_COUNTRY"]

    assert "simplicity.unused_join" in rules(simplicity.check(changed(valid, forget)), "warning")


# --- platform ---


def test_platform_persistence(valid: Store) -> None:
    parameters = [{"name": "IP_A", "type": "DATE"}]
    assert "platform.persist_parameters" in rules(platform.check(changed(valid, lambda o: o.update(persisted=True, parameters=parameters))))
    assert platform.check(changed(valid, lambda o: o.update(persisted=True))) == []

    put(valid, {**design(), "data_access_control": "DAC_REGION"})
    put(valid, {**design(), "name": "HL_F_TOP", "persisted": True, "nodes": [{"type": "source", "name": "Base", "object": "HL_F_SALES_ORDER_ITEMS"}]})
    assert "platform.persist_protected" in rules(platform.check(State(valid)))


PLATFORM: list[tuple[str, Change]] = [
    ("platform.fact_measure", lambda o: [c.update(role="attribute") for c in o["columns"] if c["role"] == "measure"]),
    ("platform.semantic_usage", lambda o: o.update(type="analytic_model")),
    ("platform.association_target", lambda o: o.update(associations=[{"name": "A", "target": "NOPE", "kind": "dimension", "on": [{"left": "CUSTOMER", "right": "K"}]}])),
    ("platform.association_keys", lambda o: o.update(associations=[{"name": "A", "target": "VBAP", "kind": "dimension", "on": [{"left": "SALES_ORDER", "right": "VBELN"}]}])),
    ("platform.association_column", lambda o: o.update(associations=[{"name": "A", "target": "KNA1", "kind": "dimension", "on": [{"left": "KUNNR", "right": "KUNNR"}]}])),
]


@pytest.mark.parametrize(("rule", "change"), PLATFORM, ids=[r for r, _ in PLATFORM])
def test_platform_rejects(valid: Store, rule: str, change: Any) -> None:
    assert rule in rules(platform.check(changed(valid, change)))
