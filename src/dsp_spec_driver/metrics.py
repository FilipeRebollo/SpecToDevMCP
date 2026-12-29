"""Figures for the status report. Everything is computed from the stored state and the event log, never estimated by the agent."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Literal

from . import approvals, workflow
from . import models as m
from .models import PHASES, Phase
from .state import State
from .store import digest, now
from .validators import forward, reuse, run_design

Stage = Literal["captured", "designed", "built", "verified"]
STAGES: tuple[Stage, ...] = ("captured", "designed", "built", "verified")
# Weighted milestones: credit is given only for a stage that is complete and checked, never for work in progress.
CREDIT: dict[Stage, int] = {"captured": 10, "designed": 40, "built": 75, "verified": 100}
OLD_QUESTION_DAYS = 5  # a blocking question that waits this long needs action, not only attention

Level = Literal["good", "attention", "action", "none"]
SEVERITY: tuple[Level, ...] = ("none", "good", "attention", "action")


@dataclass
class Pending:
    title: str
    detail: str
    owner: str  # Business, Approver or Development
    blocking: bool
    since: str = ""

    def days(self, today: str) -> int | None:
        return (_time(today).date() - _time(self.since).date()).days if self.since else None


@dataclass
class Area:
    name: str
    level: Level
    reason: str


@dataclass
class PhaseStep:
    phase: Phase
    status: Literal["done", "current", "ahead"]
    date: str  # when it was completed or, for the current phase, entered
    work: str  # such as "3 of 5 views built"


@dataclass
class Point:
    label: str
    scope: int
    designed: int
    built: int
    verified: int


@dataclass
class Report:
    name: str
    at: str
    phase: Phase
    requirements: list[m.Requirement]
    stage: dict[str, Stage]
    objects: dict[str, list[str]]
    waived: set[str]
    open_items: int
    skipped_items: int
    total_items: int
    progress: int
    reached: dict[Stage, int]
    phases: list[PhaseStep]
    areas: list[Area]
    pending: list[Pending]
    watch: list[tuple[str, str]]
    quality: list[tuple[str, str, str]]
    history: list[Point]
    built_objects: set[str]
    previous: dict[str, Any] | None = None
    news: list[str] = field(default_factory=list)

    @property
    def scope(self) -> int:
        """Known requirements plus FSD items nobody has read yet. Each of those counts as at least one requirement."""
        return len(self.requirements) + self.open_items

    @property
    def health(self) -> Level:
        return max((a.level for a in self.areas), key=SEVERITY.index, default="none")

    def snapshot(self) -> dict[str, Any]:
        reached = {str(s): n for s, n in self.reached.items()}
        return {"progress": self.progress, "scope": self.scope, **reached, "pending": len(self.pending), "phase": str(self.phase)}


@dataclass
class Event:
    at: str
    action: str
    subject: str
    detail: str


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _count(number: int, one: str, many: str = "") -> str:
    return f"{number:,} {one if number == 1 else many or one + 's'}"


def _percent(part: int, whole: int) -> int:
    """Rounded down, so that 100 % always means everything."""
    return 100 * part // whole if whole else 0


def _objects(state: State) -> dict[str, list[str]]:
    """Requirement ID -> design objects that carry it."""
    out: dict[str, list[str]] = {}
    for d in state.designs.values():
        reads = {n.object for n in d.nodes if isinstance(n, m.SourceNode)}
        ids = {r for kind, _, refs in forward.references(d) for r in refs
               if r in state.requirements and kind in forward.SATISFIED_BY[state.requirements[r].type]}  # fmt: skip
        for e in state.discoveries.values():
            if any(o.verdict == "reuse" and o.name in reads for o in e.objects):
                ids |= {r for r in e.requirement_ids if r in state.requirements and state.requirements[r].type == "source"}
        for r in ids:
            out.setdefault(r, []).append(d.name)
    return out


def _stages(state: State, objects: dict[str, list[str]], built: set[str]) -> dict[str, Stage]:
    """The last stage each requirement has fully reached. A later stage never counts if an earlier one is missing."""
    missing = {f.item for f in forward.check_design(state) if f.rule in {"forward.not_designed", "forward.field_lost"}}
    changed = {f.item for f in forward.check_requirements(state) if f.rule in {"forward.origin", "forward.stale_requirement"}}
    untested = {r.id for r in forward.untested(state)}
    failed = {r for t in state.tests.values() if t.result and t.result.status == "fail" for r in t.requirement_ids}
    out: dict[str, Stage] = {}
    for r in state.requirements:
        if r in missing or r in changed or not objects.get(r):
            out[r] = "captured"
        elif not set(objects[r]) <= built:
            out[r] = "designed"
        else:
            out[r] = "built" if r in untested or r in failed else "verified"
    return out


def _history(state: State, events: list[Event], stage: dict[str, Stage], objects: dict[str, list[str]]) -> list[Point]:
    """Requirements in scope, designed, built and verified over time.

    Scope is what the log says. The other lines show when the results that are valid today were reached.
    """
    if not events:
        return []
    last: dict[tuple[str, str], str] = {(e.action, e.subject): e.at for e in events}
    dates: dict[Stage, list[str]] = {"designed": [], "built": [], "verified": []}
    for r, reached in stage.items():
        at = ""
        for step in STAGES[1 : STAGES.index(reached) + 1]:
            if step == "verified":
                passed = [last.get(("test_saved", t.id), "") for t in state.tests.values()
                          if r in t.requirement_ids and t.result and t.result.status == "pass"]  # fmt: skip
                approval = state.approval("waiver", r)
                at = max(at, min(filter(None, passed), default="") or (approval.approved_at if approval else ""))
            else:
                action = "design_saved" if step == "designed" else "build_recorded"
                at = max([at, *(last.get((action, o), "") for o in objects[r])])
            dates[step].append(at)

    known: set[str] = set()
    scope: list[tuple[str, int]] = []
    for e in events:
        if e.action == "requirement_saved":
            known.add(e.subject)
        elif e.action == "requirement_removed":
            known.discard(e.subject)
        scope.append((e.at, len(known)))

    start, end = _time(events[0].at), _time(now())
    daily = end.date() - start.date() >= timedelta(days=3)
    step_size = timedelta(days=1) if daily else timedelta(hours=1)
    moment = start.replace(hour=0, minute=0, second=0) if daily else start.replace(minute=0, second=0)
    points = []
    while moment <= end:
        limit = (moment + step_size).isoformat(timespec="seconds")
        points.append(Point(
            moment.strftime("%d %b") if daily else moment.strftime("%d %b %H:00"),
            next((n for at, n in reversed(scope) if at < limit), 0),
            *(sum(at < limit for at in dates[s]) for s in STAGES[1:]),
        ))  # fmt: skip
        moment += step_size
    return points


def _phases(state: State, phase: Phase, events: list[Event], built: set[str], report_work: dict[Stage, int]) -> list[PhaseStep]:
    left = {json.loads(e.detail)["from"]: e.at for e in events if e.action == "phase_advanced"}
    entered = {e.subject: e.at for e in events if e.action in {"phase_advanced", "phase_reopened"}}
    entered.setdefault(Phase.INTAKE, events[0].at if events else "")
    total = len(state.requirements)
    sources = [r for r in state.requirements.values() if r.type == "source"]
    found = len(sources) - sum(f.item in state.requirements for f in reuse.check_discovery(state)) if sources else 0
    work = {
        Phase.INTAKE: _count(len(state.documents), "document"),
        Phase.REQUIREMENTS: f"{len(state.fsd_items) - len(state.open_items):,} of {len(state.fsd_items):,} FSD items handled",
        Phase.DISCOVERY: f"{max(0, found)} of {_count(len(sources), 'source')} found",
        Phase.DESIGN: f"{report_work['designed']:,} of {total:,} requirements designed",
        Phase.BUILD: f"{len(built)} of {_count(len(state.designs), 'view')} built",
        Phase.TEST: f"{report_work['verified']:,} of {total:,} requirements verified",
        Phase.RELEASE: "Transport checklist",
    }
    steps = []
    for p in PHASES[:-1]:
        position = PHASES.index(p) - PHASES.index(phase)
        status: Literal["done", "current", "ahead"] = "done" if position < 0 else "current" if position == 0 else "ahead"
        steps.append(PhaseStep(p, status, left.get(p, "") if status == "done" else entered.get(p, "") if status == "current" else "", work[p]))
    return steps


def _pending(state: State, phase: Phase, events: list[Event], built: set[str]) -> list[Pending]:
    first: dict[tuple[str, str], str] = {}
    last: dict[tuple[str, str], str] = {}
    for e in events:
        first.setdefault((e.action, e.subject), e.at)
        last[(e.action, e.subject)] = e.at
    out = []
    for q in state.questions.values():
        if q.answer is None:
            affects = f"Affects {', '.join(q.affects)}." if q.affects else ""
            out.append(Pending(q.text, f"{q.id}. {affects}".strip(), "Business", q.blocking, first.get(("question_saved", q.id), "")))
    asked = set()
    for request in approvals.pending(state):
        asked.add(request.id)
        if request.subject == "question":
            continue
        title = {"decision": "Approve a decision", "waiver": "Approve a test waiver"}.get(request.subject, f"Approve the {request.subject}")
        detail = request.reason
        if request.subject == "decision":
            detail = state.decisions[request.target].choice
        out.append(Pending(title, f"{request.target}. {detail}".strip(". ") + "." if request.target else "", "Approver", True, request.requested_at))
    for d in state.decisions.values():
        if not state.decision_approved(d.id) and f"decision:{d.id}" not in asked:
            out.append(Pending("Approve a decision", f"{d.id}. {d.choice}", "Approver", True, last.get(("decision_saved", d.id), "")))

    waiting = len(state.waiting_items)
    if unread := len(state.open_items) - waiting:
        sections = {i.section_id for i in state.open_items if i.id not in state.waiting_items}
        out.append(Pending(f"Turn {_count(unread, 'FSD item')} into requirements", f"In {_count(len(sections), 'section')}.", "Development", True))
    changed = [f.item for f in forward.check_requirements(state) if f.rule in {"forward.stale_requirement", "forward.origin"}]
    if changed:
        out.append(Pending(f"Review {_count(len(changed), 'requirement')} after a change", ", ".join(changed[:8]), "Development", True))
    if state.designs:
        broken = [f for f in run_design(state) if f.severity == "error" and not f.rule.startswith("forward.open_")]
        coverage = [f for f in broken if f.rule in {"forward.not_designed", "forward.field_lost"}]
        if coverage:
            out.append(Pending(f"Design {_count(len(coverage), 'requirement')}", ", ".join(f.item for f in coverage[:8]), "Development", True))
        if others := [f for f in broken if f not in coverage]:
            out.append(Pending(f"Fix {_count(len(others), 'design check')}", f"{others[0].item}: {others[0].reason}", "Development", True))
        if PHASES.index(phase) >= PHASES.index(Phase.BUILD):
            for name, obj in state.designs.items():
                if name in built:
                    continue
                build = state.builds.get(name)
                if build and build.based_on == digest(obj):
                    out.append(Pending(f"Correct {name}", "; ".join(build.differences[:3]), "Development", True, last.get(("build_recorded", name), "")))
                else:
                    out.append(Pending(f"{'Update' if build else 'Build'} {name}", "The design changed after the build." if build else obj.business_name, "Development", True))
    for t in state.tests.values():
        if t.result and t.result.status == "fail":
            detail = f"Expected {t.expected}, got {t.result.actual}. Affects {', '.join(t.requirement_ids)}."
            out.append(Pending(f"Fix failed test {t.id}", detail, "Development", True, last.get(("test_saved", t.id), "")))
    if phase == Phase.TEST and (left := [r.id for r in forward.untested(state)]):
        out.append(Pending(f"Verify {_count(len(left), 'requirement')}", ", ".join(left[:8]) + (" and more" if len(left) > 8 else ""), "Development", True))
    if phase == Phase.RELEASE:
        out.append(Pending("Complete the transport checklist", "See the technical documentation.", "Development", True))
    order = {"Business": 0, "Approver": 1, "Development": 2}
    return sorted(out, key=lambda p: (order[p.owner], not p.blocking, p.since or "9"))


def _areas(state: State, phase: Phase, pending: list[Pending], built: set[str], at: str) -> list[Area]:
    """Health by fixed criteria. The report prints these criteria, so nobody has to interpret a colour."""
    questions = [p for p in pending if p.owner == "Business" and p.blocking]
    old = [p for p in questions if (p.days(at) or 0) >= OLD_QUESTION_DAYS]
    changed = [p for p in pending if p.title.endswith("after a change")]
    if not state.fsd_items:
        scope = Area("Scope", "none", "No FSD registered yet")
    elif old:
        scope = Area("Scope", "action", f"{_count(len(old), 'blocking question')} open for {OLD_QUESTION_DAYS} days or more")
    elif questions or changed:
        scope = Area("Scope", "attention", f"{_count(len(questions), 'blocking question')} open" if questions else "Requirements changed and need a review")
    else:
        scope = Area("Scope", "good", "No blocking question")

    later = PHASES.index(phase) > PHASES.index(Phase.DESIGN)
    failing = [p for p in pending if p.title.startswith("Fix ") and "design check" in p.title]
    if not state.designs:
        design = Area("Design", "none", "Not started")
    elif failing:
        design = Area("Design", "attention", f"{failing[0].title.removeprefix('Fix ')} not met")
    elif state.builds and not state.approval("design"):
        design = Area("Design", "attention", "The design changed and needs a new approval")
    else:
        design = Area("Design", "good", "Approved" if state.approval("design") else "In progress, checks passed")

    wrong = [n for n, b in state.builds.items() if n in state.designs and n not in built]
    if wrong:
        build = Area("Build", "attention", f"{_count(len(wrong), 'view')} not matching the design")
    elif not state.builds:
        build = Area("Build", "none", "No view built yet" if later else "Not started")
    else:
        build = Area("Build", "good", "Built views match the design")

    failed = sum(1 for t in state.tests.values() if t.result and t.result.status == "fail")
    stale = sum(1 for t in state.tests.values() if t.result and t.result.status == "pass" and forward.test_is_stale(state, t))
    if failed:
        test = Area("Testing", "action", f"{_count(failed, 'failed test')}")
    elif stale:
        test = Area("Testing", "attention", f"{_count(stale, 'test')} to repeat after a change")
    elif not any(t.result for t in state.tests.values()):
        test = Area("Testing", "none", "Not started")
    else:
        test = Area("Testing", "good", "No failed test")
    areas = [scope, design, build, test]
    if not state.store.log_is_intact():
        areas.append(Area("Audit trail", "action", "The event log was changed outside the application"))
    return areas


def _watch(state: State, waived: set[str], skipped: int) -> list[tuple[str, str]]:
    """Things that are accepted or unproven, so that nobody is surprised later."""
    out = []
    if waived:
        reasons = [f"{r}: {state.requests[f'waiver:{r}'].reason}" for r in sorted(waived) if f"waiver:{r}" in state.requests]
        out.append((f"{_count(len(waived), 'requirement')} accepted without a test", " ".join(reasons[:4])))
    if skipped:
        out.append((f"{_count(skipped, 'FSD item')} skipped", "Nothing is built for this part. The requirements document gives the reasons."))
    if left_out := state.store.logged("table_parts_left_out"):
        columns = sorted({c for _, detail in left_out for c in detail["columns"]})
        out.append(("Parts of FSD tables left out", f"Columns read as not asking for anything: {', '.join(columns) or 'none, only values'}."))
    claimed = sum(d.status == "claimed" for d in state.discoveries.values()) + sum(b.status == "claimed" for b in state.builds.values())
    claimed += sum(t.evidence_status == "claimed" for t in state.tests.values())
    if claimed:
        out.append((f"{_count(claimed, 'piece')} of evidence not confirmed", "The agent reported the result, but no editor hook saw the Datasphere call. Spot-check them."))
    if state.designs and (warnings := [f for f in run_design(state) if f.severity == "warning"]):
        out.append((_count(len(warnings), "design warning"), f"{warnings[0].item}: {warnings[0].reason}"))
    if state.rules and state.rules.sample:
        out.append(("Sample naming rules in use", "The rules file is marked as a sample, not as your company's rules."))
    return out


def _quality(state: State, events: list[Event]) -> list[tuple[str, str, str]]:
    out = []
    builds: dict[str, bool] = {}
    tests: dict[str, bool] = {}
    for e in events:
        if e.action == "build_recorded":
            builds.setdefault(e.subject, not json.loads(e.detail)["differences"])
        elif e.action == "test_saved" and (status := json.loads(e.detail)["status"]) != "not run":
            tests.setdefault(e.subject, status == "pass")
    if builds:
        out.append(("Views right first time", f"{sum(builds.values())} of {len(builds)}", "Matched the design at the first check"))
    if tests:
        out.append(("Tests passed first time", f"{sum(tests.values())} of {len(tests)}", "Passed at the first run"))
    read = {n.object for d in state.designs.values() for n in d.nodes if isinstance(n, m.SourceNode)}
    if state.designs:
        out.append(("Existing objects reused", f"{len(read & set(state.reused))}", f"Next to {_count(len(state.designs), 'new view')}"))
    approved = next((e.at for e in events if e.action == "approved" and e.subject == "requirements:"), "")
    if approved:
        before: set[str] = set()
        added, removed = 0, 0
        for e in events:
            if e.action == "requirement_saved":
                added += e.at > approved and e.subject not in before
                before.add(e.subject)
            elif e.action == "requirement_removed":
                removed += e.at > approved
                before.discard(e.subject)
        out.append(("Scope change", f"+{added} / -{removed}", "Requirements added and removed after the first approval"))
    if any(e.action == "phase_advanced" for e in events):
        out.append(("Phases reopened", str(sum(e.action == "phase_reopened" for e in events)), "Times an earlier phase had to be done again"))
    asked = {e.subject: e.at for e in events if e.action == "question_saved"}
    times = [(_time(e.at) - _time(asked[e.subject])).total_seconds() / 86400 for e in events if e.action == "question_answered" and e.subject in asked]
    if times:
        middle = median(times)
        out.append(("Time to an answer", "under 1 day" if middle < 1 else f"{middle:.0f} day{'s' if round(middle) != 1 else ''}", f"Median of {_count(len(times), 'answered question')}"))
    return out


def _news(report: Report, events: list[Event], since: str) -> list[str]:
    """What happened after the previous report, in words."""
    old = report.previous
    if not old:
        return []
    out = []
    if (phase := str(old["phase"])) != report.phase:
        out.append(f"The project moved from {phase} to {report.phase}.")
    for stage, verb in (("captured", "captured"), ("designed", "designed"), ("built", "built"), ("verified", "verified")):
        change = report.reached[stage] - int(old[stage])  # type: ignore[index]
        if change > 0:
            out.append(f"{_count(change, 'more requirement')} {verb}.")
        elif change < 0:
            out.append(f"{_count(-change, 'fewer requirement')} {verb}, because of a change, a removal or a failed test.")
    recent = [e for e in events if e.at > since]
    done = Counter(e.action for e in recent)
    if done["question_answered"]:
        out.append(f"{_count(done['question_answered'], 'question')} answered.")
    given = [e.subject.rstrip(":").replace(":", " ") for e in recent if e.action == "approved"]
    if given:
        out.append(f"Approved: {', '.join(dict.fromkeys(given))}.")
    return out


def _previous(state: State, at: str, since: str | None) -> tuple[str, dict[str, Any]] | None:
    """The last report of an earlier day, or the last one up to a given day."""
    rows = state.store.logged("status_reported")
    fits = [r for r in rows if (r[0][:10] <= since if since else r[0][:10] < at[:10])]
    return fits[-1] if fits else None


def build_report(state: State, since: str | None = None) -> Report:
    store = state.store
    phase = workflow.current_phase(store, state)
    events = [Event(r["at"], r["action"], r["subject"], r["detail"]) for r in store.db.execute("SELECT * FROM event ORDER BY seq")]
    at = now()
    built = {n for n, d in state.designs.items() if (b := state.builds.get(n)) and not b.differences and b.based_on == digest(d)}
    objects = _objects(state)
    stage = _stages(state, objects, built)
    reached: dict[Stage, int] = {s: sum(STAGES.index(x) >= STAGES.index(s) for x in stage.values()) for s in STAGES}
    skipped = sum(map(state.is_dismissed, state.fsd_items.values()))
    waived = {r for r, s in stage.items() if s == "verified" and state.waived(r)}
    pending = _pending(state, phase, events, built)
    report = Report(
        name=store.setting("name"), at=at, phase=phase, requirements=list(state.requirements.values()), stage=stage, objects=objects,
        waived=waived, open_items=len(state.open_items), skipped_items=skipped, total_items=len(state.fsd_items),
        progress=_percent(sum(CREDIT[s] for s in stage.values()), 100 * (len(stage) + len(state.open_items))), reached=reached,
        phases=_phases(state, phase, events, built, reached), areas=_areas(state, phase, pending, built, at), pending=pending,
        watch=_watch(state, waived, skipped), quality=_quality(state, events), history=_history(state, events, stage, objects), built_objects=built,
    )  # fmt: skip
    if found := _previous(state, at, since):
        report.previous = {**found[1], "at": found[0]}
        report.news = _news(report, events, found[0])
    return report


def remember(state: State, report: Report) -> None:
    """Keep the figures, so that the next report can show what changed."""
    rows = state.store.logged("status_reported")
    if not rows or rows[-1][0][:10] != report.at[:10] or rows[-1][1] != report.snapshot():
        state.store.log("status_reported", report.at, report.snapshot())
