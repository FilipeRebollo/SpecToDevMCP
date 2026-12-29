"""The status report: figures that match the state, and a page that is safe to open."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "examples"))

from status_report import VIEWS, Clock, play, sample_project, test  # noqa: E402

from dsp_spec_driver import cli, service, workflow  # noqa: E402
from dsp_spec_driver import models as m  # noqa: E402
from dsp_spec_driver.metrics import build_report  # noqa: E402
from dsp_spec_driver.models import Phase  # noqa: E402
from dsp_spec_driver.render.documents import render_report  # noqa: E402
from dsp_spec_driver.render.report import status_report  # noqa: E402
from dsp_spec_driver.state import State  # noqa: E402
from dsp_spec_driver.store import DriverError, Store  # noqa: E402

test.__test__ = False  # type: ignore[attr-defined]  # a helper of the sample, not a test


@pytest.fixture
def empty(tmp_path: Path) -> Iterator[tuple[Store, Clock]]:
    with sample_project(tmp_path) as made:
        yield made


@pytest.fixture
def sample(empty: tuple[Store, Clock]) -> tuple[Store, Clock]:
    play(*empty)
    return empty


def test_figures_match_the_state(sample: tuple[Store, Clock]) -> None:
    r = build_report(State(sample[0]))
    assert r.phase == Phase.TEST and r.scope == 49
    assert r.reached == {"captured": 49, "designed": 49, "built": 49, "verified": 28}
    assert r.progress == (28 * 100 + 21 * 75) // 49 == 89
    assert r.health == "action" and [a.name for a in r.areas if a.level == "action"] == ["Testing"]
    assert len(r.waived) == 1
    assert [(p.owner, p.title) for p in r.pending] == [
        ("Business", "Are cancelled invoices part of the open value?"), ("Development", "Fix failed test T-003"), ("Development", "Verify 21 requirements"),
    ]  # fmt: skip
    quality = {name: value for name, value, _ in r.quality}
    assert quality["Views right first time"] == "3 of 4" and quality["Tests passed first time"] == "2 of 3"
    assert quality["Time to an answer"] == "3 days" and quality["Scope change"] == "+0 / -0"


def test_history_ends_at_the_current_figures(sample: tuple[Store, Clock]) -> None:
    r = build_report(State(sample[0]))
    last = r.history[-1]
    assert (last.scope, last.designed, last.built, last.verified) == (49, 49, 49, 28)
    assert r.history[0].label == "30 Nov" and r.history[0].verified == 0
    for a, b in zip(r.history, r.history[1:], strict=False):
        assert a.designed <= b.designed and a.built <= b.built and a.verified <= b.verified


def test_a_change_takes_progress_back(sample: tuple[Store, Clock]) -> None:
    store = sample[0]
    before = build_report(State(store))
    fsd = store.project / "docs" / "fsd.md"
    fsd.write_text(fsd.read_text(encoding="utf-8").replace("| Carrier | String(20) |", "| Carrier | String(40) |"), encoding="utf-8")
    service.register_document(store, "docs/fsd.md", "fsd")
    after = build_report(State(store))
    assert after.phase == Phase.REQUIREMENTS and after.progress < before.progress
    carrier = next(q.id for q in after.requirements if q.field_name == "Carrier")
    assert before.stage[carrier] == "verified" and after.stage[carrier] == "captured"
    assert "Review 1 requirement after a change" in [p.title for p in after.pending]
    assert dict((n, v) for n, v, _ in after.quality)["Phases reopened"] == "1"


def test_unread_items_keep_progress_low(empty: tuple[Store, Clock]) -> None:
    store = empty[0]
    assert "not registered" in status_report(State(store), build_report(State(store)))
    rows = "".join(f"| Field {n} | Date |\n" for n in range(100))
    (store.project / "docs").mkdir(exist_ok=True)
    (store.project / "docs" / "fsd.md").write_text("## 1. Fields\n\n| Field | Type |\n|---|---|\n" + rows, encoding="utf-8")
    service.register_document(store, "docs/fsd.md", "fsd")
    workflow.advance(store, State(store))
    service.save_requirements(store, [m.RequirementIn.model_validate({"type": "field", "item_id": "S01.01", "field_name": "Field 0"})], [], [])
    r = build_report(State(store))
    assert (r.scope, r.reached["captured"], r.progress) == (100, 1, 0)
    assert r.pending[0].title == "Turn 99 FSD items into requirements"


def test_a_blocking_question_gets_more_urgent(empty: tuple[Store, Clock]) -> None:
    store, clock = empty
    (store.project / "docs").mkdir(exist_ok=True)
    (store.project / "docs" / "fsd.md").write_text("## 1. Rules\n\n- Old orders are left out.\n", encoding="utf-8")
    service.register_document(store, "docs/fsd.md", "fsd")
    workflow.advance(store, State(store))
    service.save_question(store, m.QuestionIn(text="How old?", affects=["S01.01"]))
    assert build_report(State(store)).health == "attention"
    clock.next_day(6)
    r = build_report(State(store))
    assert r.health == "action" and r.pending[0].days(r.at) == 6
    assert "1 decision or approval blocks progress" in status_report(State(store), r)


def test_each_report_compares_with_an_earlier_one(sample: tuple[Store, Clock]) -> None:
    store, clock = sample
    first = build_report(State(store))
    assert first.previous and first.previous["at"].startswith("2026-12-20") and "28 more requirements verified." in first.news
    render_report(State(store))
    render_report(State(store))
    assert len(store.logged("status_reported")) == 2  # an unchanged report is remembered once
    clock.next_day()
    ids = [i for i, names in first.objects.items() if VIEWS["RETURNS"][0] in names]
    test(store, "RETURNS", ids, "Compare every field with the source table.")
    assert f"{len(ids)} more requirements verified." in build_report(State(store)).news
    since = build_report(State(store), "2026-12-21")
    assert since.previous and since.previous["at"].startswith("2026-12-20")
    assert build_report(State(store), "2026-12-01").previous is None


def test_the_page_is_self_contained_and_escapes_text(sample: tuple[Store, Clock]) -> None:
    store = sample[0]
    store.set_setting("name", "<script>alert(1)</script>")
    service.save_question(store, m.QuestionIn(text='</script><img src=x onerror="alert(1)">', blocking=False))
    page = status_report(State(store), build_report(State(store)))
    assert "<script>alert" not in page and "<img" not in page
    assert not re.search(r"(?:src|href)=\"(?!solution_diagram\.html)", page) and "http" not in page
    assert page.count("<tr data-stage=") == 49
    assert "Action required: 1 failed test." in page


def test_the_command_writes_the_report(sample: tuple[Store, Clock], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("DSP_SPEC_PROJECT", str(sample[0].project))
    cli.report("2026-12-20")
    assert "status_report.html" in capsys.readouterr().out
    assert (sample[0].project / "docs" / "dsp" / "status_report.html").is_file()
    with pytest.raises(DriverError):
        cli.report("20.12.2026")
