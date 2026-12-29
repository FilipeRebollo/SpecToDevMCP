"""A large FSD: few round trips, nothing lost, and no stall on unclear items."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from dsp_spec_driver import models as m
from dsp_spec_driver import service, workflow
from dsp_spec_driver.approvals import answer
from dsp_spec_driver.render.documents import requirements as requirements_document
from dsp_spec_driver.state import State
from dsp_spec_driver.store import DriverError, Store


def start(store: Store, project: Path, text: str) -> None:
    (project / "docs" / "large_fsd.md").write_text(text, encoding="utf-8")
    service.register_document(store, "docs/large_fsd.md", "fsd")
    assert workflow.advance(store, State(store))["advanced"]


def rows(count: int, rule: str = "1:1", start_at: int = 0) -> str:
    body = "".join(f"| Field {i:03d} | Char | 10 | {rule} | note {i} |\n" for i in range(start_at, start_at + count))
    return "| Field | Type | Length | Logic | Comment |\n|---|---|---|---|---|\n" + body


def table(ids: list[str], **more: Any) -> m.FieldTable:
    base: dict[str, Any] = {
        "first_item": ids[0], "last_item": ids[-1], "name_column": "Field", "type_columns": ["Type", "Length"],
        "rule_columns": ["Logic"], "no_rule_values": ["1:1"], "ignore_columns": ["Comment"],
    }  # fmt: skip
    return m.FieldTable(**{**base, **more})


def next_ids(store: Store) -> list[str]:
    return list(workflow.next_action(store, State(store))["untrusted_fsd_text"])


def save(store: Store, *tables: m.FieldTable, requirements: list[m.RequirementIn] | None = None) -> dict[str, Any]:
    return service.save_requirements(store, requirements or [], [], [], list(tables))


def test_700_rows_need_few_calls(store: Store, project: Path) -> None:
    start(store, project, "# FSD\n\n## 1. Fields\n\n" + rows(700))
    ids, calls = next_ids(store), 0
    while ids:
        result = save(store, table(ids))
        assert not result["rejected"]
        ids, calls = list(result["next_task"].get("untrusted_fsd_text", {})), calls + 1
    state = State(store)
    assert calls <= 8 and not state.open_items and len(state.requirements) == 700
    r = next(x for x in state.requirements.values() if x.field_name == "Field 007")
    assert (r.data_type, r.quote) == ("Char 10", "Field 007")


def test_a_rule_cell_becomes_a_rule_with_its_quote(store: Store, project: Path) -> None:
    start(store, project, "# FSD\n\n## 1. Fields\n\n" + rows(1) + rows(1, "Quantity * Price", 1).split("\n", 2)[2])
    assert not save(store, table(next_ids(store)))["rejected"]
    rules = [r for r in State(store).requirements.values() if r.type == "rule"]
    assert [(r.item_id, r.quote) for r in rules] == [("S01.02", "Quantity * Price")]
    assert "| Comment | 1:1 |" in requirements_document(State(store))


def test_rows_with_an_unnamed_column_stay_open(store: Store, project: Path) -> None:
    start(store, project, "# FSD\n\n## 1. Fields\n\n" + rows(3, "Quantity * Price"))
    result = save(store, table(next_ids(store), rule_columns=[]))
    assert result["open_items_left"] == 3 and len(result["rejected"]) == 1 and "Logic" in result["rejected"][0]["reason"]
    result = save(store, table(next_ids(store), skip_items=["S01.02"]))
    assert list(result["next_task"]["untrusted_fsd_text"]) == ["S01.02"]


def test_a_wrong_range_is_refused(store: Store, project: Path) -> None:
    start(store, project, "# FSD\n\n## 1. A\n\n" + rows(2) + "\n## 2. B\n\n" + rows(2))
    for ids in (["S01.01", "S02.01"], ["S01.02", "S01.01"], ["S09.01", "S09.02"]):
        with pytest.raises(DriverError):
            save(store, table(ids))
    with pytest.raises(DriverError):
        save(store, table(["S01.01", "S01.02"], ignore_columns=["Comment", "Field"]))


def test_a_batch_crosses_sections_but_stays_readable(store: Store, project: Path) -> None:
    start(store, project, "# FSD\n\n" + "".join(f"## {n}. Part {n}\n\n- Rule A{n} applies.\n- Rule B{n} applies.\n\n" for n in range(1, 31)))
    ids = next_ids(store)
    assert len(ids) == workflow.BATCH_TEXTS and len({i.split(".")[0] for i in ids}) == 15


def test_items_with_an_open_question_do_not_stop_the_rest(store: Store, project: Path) -> None:
    start(store, project, "# FSD\n\n## 1. A\n\n- Unclear one.\n- Unclear two.\n- Clear three.\n")
    for item in ("S01.01", "S01.02"):
        service.save_question(store, m.QuestionIn(text=f"What does {item} mean?", affects=[item], blocking=item == "S01.01"))
    assert next_ids(store) == ["S01.03"]
    rule = m.RequirementIn(type="rule", item_id="S01.03", statement="Three.", quote="Clear three")
    result = save(store, requirements=[rule])
    assert result["open_items_left"] == 2 and "Q-001" in result["next_task"]["task"]  # still open, so the phase cannot end
    assert not workflow.advance(store, State(store))["advanced"]
    answer(store, "Q-001", "Leave out cancelled orders.", "in_chat")
    task = workflow.next_action(store, State(store))
    assert list(task["untrusted_fsd_text"]) == ["S01.01"] and task["answers_from_user"][0]["answer"] == "Leave out cancelled orders."
    save(store, requirements=[rule.model_copy(update={"item_id": "S01.01", "quote": "Unclear one"})])
    assert "Q-002" in workflow.next_action(store, State(store))["task"]
