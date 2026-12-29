"""The status report: one self-contained page for a status meeting. It opens offline and prints to PDF."""

from __future__ import annotations

import json
from datetime import datetime
from html import escape

from ..metrics import CREDIT, OLD_QUESTION_DAYS, STAGES, Level, Point, Report, Stage
from ..models import Phase, Requirement
from ..state import State

HEALTH: dict[Level, tuple[str, str]] = {
    "good": ("✓", "Good"), "attention": ("!", "Needs attention"), "action": ("✕", "Action required"), "none": ("–", "Not started"),
}  # fmt: skip
OVERALL: dict[Level, str] = {"good": "No open issues", "attention": "Needs attention", "action": "Action required", "none": "Not started"}
STAGE_LABEL: dict[Stage, str] = {"captured": "Captured", "designed": "Designed", "built": "Built", "verified": "Verified"}
STAGE_MEANING: dict[Stage, str] = {
    "captured": "Taken from the FSD, with its origin", "designed": "Mapped to a view that passed the design checks",
    "built": "In deployed views that match the design", "verified": "Passed a test, or accepted without one",
}  # fmt: skip
LEGEND: dict[str, str] = {
    "verified": "Verified", "built": "Built", "designed": "Designed", "captured": "Captured only", "open": "Not read yet", "scope": "In scope",
}  # fmt: skip
MAX_SECTIONS = 12


def e(value: object) -> str:
    return escape(str(value))


def _day(value: str, year: bool = False) -> str:
    return datetime.fromisoformat(value).strftime("%d %b %Y" if year else "%d %b") if value else ""


def _badge(level: Level, text: str) -> str:
    return f'<span class="badge {level}"><i aria-hidden="true">{HEALTH[level][0]}</i>{e(text)}</span>'


def _table(headers: list[str], rows: list[list[str]], css: str = "") -> str:
    """Cells are HTML that the caller has already escaped."""
    head = "".join(f'<th scope="col">{e(h)}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table class="{css}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _headline(r: Report) -> str:
    if r.phase == Phase.DONE:
        return "The data product is complete. Every requirement is verified and the release checklist is confirmed."
    if not r.total_items:
        return "The project has started. The functional specification is not registered yet."
    parts = [f"The project is in the {r.phase} phase. {r.reached['verified']:,} of {r.scope:,} requirements are verified."]
    if urgent := [a for a in r.areas if a.level == r.health] if r.health in {"attention", "action"} else []:
        parts.append(f"{OVERALL[r.health]}: {'; '.join(a.reason[0].lower() + a.reason[1:] for a in urgent)}.")
    asks = sum(p.blocking and p.owner != "Development" for p in r.pending)
    if asks:
        parts.append(f"{asks} {'decision or approval blocks' if asks == 1 else 'decisions or approvals block'} progress.")
    return " ".join(parts)


def _summary(r: Report) -> str:
    change = f'<p class="note">{100 * r.reached["verified"] // max(1, r.scope)}% is fully verified.</p>'
    if r.previous:
        points = r.progress - int(r.previous["progress"])
        change += f'<p class="note">{"+" if points >= 0 else "−"}{abs(points)} points since {_day(r.previous["at"])}</p>'
    areas = "".join(
        f'<tr><th scope="row">{e(a.name)}</th><td>{_badge(a.level, HEALTH[a.level][1])}</td><td>{e(a.reason)}</td></tr>' for a in r.areas
    )
    return (
        '<section class="summary"><div><h2>Development progress</h2>'
        f'<p class="hero">{r.progress}%</p><div class="meter" role="img" aria-label="{r.progress} percent complete"><span style="width:{r.progress}%"></span></div>{change}</div>'
        f'<div><h2>Health: {e(OVERALL[r.health])}</h2><div class="scroll"><table class="plain">{areas}</table></div></div></section>'
    )


def _phases(r: Report) -> str:
    words = {"done": "Done", "current": "Now", "ahead": "Not started"}
    items = []
    for s in r.phases:
        date = "" if not s.date else f" {_day(s.date)}" if s.status == "done" else f", since {_day(s.date)}"
        work = f"<small>{e(s.work)}</small>" if s.status != "ahead" else ""
        now = ' aria-current="step"' if s.status == "current" else ""
        items.append(f'<li class="{s.status}"{now}><b>{e(s.phase.capitalize())}</b><span>{words[s.status]}{date}</span>{work}</li>')
    return f'<section><h2>Phases</h2><ol class="track">{"".join(items)}</ol></section>'


def _legend(keys: list[str]) -> str:
    return '<ul class="legend">' + "".join(f'<li><i class="{k}"></i>{LEGEND[k]}</li>' for k in keys) + "</ul>"


def _funnel(r: Report) -> str:
    rows = "".join(
        f'<div class="row" title="{STAGE_LABEL[s]}: {r.reached[s]:,} of {r.scope:,}"><div><b>{STAGE_LABEL[s]}</b><small>{STAGE_MEANING[s]}</small></div>'
        f'<div class="bar"><span class="{s}" style="width:{100 * r.reached[s] / max(1, r.scope):.2f}%"></span></div>'
        f'<div class="figure">{100 * r.reached[s] // max(1, r.scope)}%<small>{r.reached[s]:,} of {r.scope:,}</small></div></div>'
        for s in STAGES
    )
    return f'<div><h2>How far the requirements are</h2><div class="rows">{rows}</div></div>'


def _burnup(points: list[Point]) -> str:
    """Line chart of scope and completed work. A line for scope makes added requirements visible."""
    title = "<h2>Progress over time</h2>"
    if len(points) < 3:
        return f'<div>{title}<p class="note">The chart appears once the project has a few hours of history.</p></div>'
    width, height, left, right, top, bottom = 560, 250, 40, 10, 10, 26
    highest = max(1, *(p.scope for p in points))
    step: int = next(s for k in range(7) for s in (10**k, 2 * 10**k, 5 * 10**k) if s * 5 >= highest)
    limit = step * ((highest + step - 1) // step)

    def x(n: int) -> float:
        return left + (width - left - right) * n / (len(points) - 1)

    def y(value: float) -> float:
        return top + (height - top - bottom) * (1 - value / limit)

    out = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Requirements in scope, designed, built and verified over time" id="burnup">']
    for value in range(0, limit + 1, step):
        out.append(f'<line x1="{left}" x2="{width - right}" y1="{y(value):.1f}" y2="{y(value):.1f}" class="{"base" if value == 0 else "grid"}"/>')
        out.append(f'<text x="{left - 8}" y="{y(value) + 4:.1f}" text-anchor="end">{value:,}</text>')
    marks = sorted({round(n * (len(points) - 1) / min(4, len(points) - 1)) for n in range(min(4, len(points) - 1) + 1)})
    for n in marks:
        anchor = "start" if n == 0 else "end" if n == len(points) - 1 else "middle"
        out.append(f'<text x="{x(n):.1f}" y="{height - 6}" text-anchor="{anchor}">{e(points[n].label)}</text>')
    for name in ("scope", "designed", "built", "verified"):
        line = " ".join(f"{x(n):.1f},{y(getattr(p, name)):.1f}" for n, p in enumerate(points))
        out.append(f'<polyline points="{line}" class="line {name}"/>')
        out.append(f'<circle cx="{x(len(points) - 1):.1f}" cy="{y(getattr(points[-1], name)):.1f}" r="4" class="dot {name}"/>')
    out.append(f'<line class="cross" y1="{top}" y2="{height - bottom}" style="display:none"/></svg>')
    data = [[p.label, p.scope, p.designed, p.built, p.verified] for p in points]
    rows = [[e(p.label), *(f"{v:,}" for v in (p.scope, p.designed, p.built, p.verified))] for p in points]
    table = _table(["Time", "In scope", "Designed", "Built", "Verified"], rows, "numbers")
    text = json.dumps({"left": left, "right": width - right, "width": width, "points": data}).replace("<", "\\u003c")
    return (
        f'<div>{title}{_legend(["scope", "designed", "built", "verified"])}<div class="chart">{"".join(out)}<div class="tip" hidden></div></div>'
        f'<script type="application/json" id="burnup-data">{text}</script><details class="screen"><summary>Show as a table</summary>{table}</details></div>'
    )


def _news(r: Report) -> str:
    if not r.previous:
        return ""
    items = "".join(f"<li>{e(n)}</li>" for n in r.news) or "<li>No change in the figures.</li>"
    return f'<section><h2>Since the report of {_day(r.previous["at"], True)}</h2><ul class="list">{items}</ul></section>'


def _pending(r: Report) -> str:
    if not r.pending:
        return "<section><h2>Pending points</h2><p>Nothing is pending.</p></section>"
    body = []
    for owner, meaning in (("Business", "Questions the specification leaves open"), ("Approver", "Waiting for a signature or approval"), ("Development", "Work of the project team")):
        points = [p for p in r.pending if p.owner == owner]
        if not points:
            continue
        rows = []
        for p in points[:15]:
            days = p.days(r.at)
            age = "" if days is None else "Since today" if days == 0 else f"{days} day{'s' if days != 1 else ''}"
            detail = f"<small>{e(p.detail)}</small>" if p.detail else ""
            rows.append([f"<b>{e(p.title)}</b>{detail}", "Blocks progress" if p.blocking else "Does not block", age or "–"])
        more = f'<p class="note">{len(points) - 15} more are in the detailed documents.</p>' if len(points) > 15 else ""
        body.append(f"<h3>{owner} <span>{meaning}</span></h3>{_table(['Point', 'Effect', 'Open for'], rows, 'pending')}{more}")
    return f"<section><h2>Pending points</h2>{''.join(body)}</section>"


def _sections(state: State, r: Report) -> str:
    """Progress by FSD section, the structure that the business knows."""
    counts: dict[str, dict[str, int]] = {}
    for q in r.requirements:
        item = state.fsd_items.get(q.item_id or "")
        row = counts.setdefault(item.section_id if item else "", {})
        row[r.stage[q.id]] = row.get(r.stage[q.id], 0) + 1
    for i in state.open_items:
        row = counts.setdefault(i.section_id, {})
        row["open"] = row.get("open", 0) + 1
    if not counts:
        return ""
    titles = {s.id: f"{s.number} {s.title}".strip() for s in state.sections}
    position = {s.id: n for n, s in enumerate(state.sections)}
    shown = sorted(counts, key=lambda s: position.get(s, len(position)))
    note = ""
    if len(shown) > MAX_SECTIONS:
        def unfinished(s: str) -> int:
            return sum(counts[s].values()) - counts[s].get("verified", 0)

        keep = set(sorted(shown, key=unfinished, reverse=True)[:MAX_SECTIONS])
        rest = [s for s in shown if s not in keep]
        note = f'<p class="note">The {MAX_SECTIONS} sections with the most open work are shown. {len(rest)} others have {sum(map(unfinished, rest))} requirements left.</p>'
        shown = [s for s in shown if s in keep]
    order = ["verified", "built", "designed", "captured", "open"]
    rows = []
    for s in shown:
        total = sum(counts[s].values())
        text = ", ".join(f"{LEGEND[k]}: {counts[s][k]}" for k in order if counts[s].get(k))
        parts = "".join(f'<span class="{k}" style="flex-grow:{counts[s][k]}"></span>' for k in order if counts[s].get(k))
        name = titles.get(s, "From approved decisions")
        rows.append(
            f'<div class="row" title="{e(text)}"><div><b>{e(name)}</b></div><div class="stack" role="img" aria-label="{e(name)}. {e(text)}">{parts}</div>'
            f'<div class="figure">{counts[s].get("verified", 0):,} of {total:,}<small>verified</small></div></div>'
        )
    used = [k for k in order if any(counts[s].get(k) for s in shown)]
    return f'<section><h2>Progress by section of the specification</h2>{_legend(used)}<div class="rows wide">{"".join(rows)}</div>{note}</section>'


def _views(state: State, r: Report) -> str:
    if not state.designs:
        return ""
    rows = []
    for d in state.designs.values():
        mine = [i for i, names in r.objects.items() if d.name in names]
        verified = sum(r.stage[i] == "verified" for i in mine)
        build = state.builds.get(d.name)
        status = _badge("good", "Built, matches the design") if d.name in r.built_objects else _badge("attention", "Differs from the design") if build else _badge("none", "Not built")
        kind = "Analytic model" if d.type == "analytic_model" else f"View, {d.semantic_usage.replace('_', ' ')}"
        rows.append([f"<b>{e(d.business_name)}</b><small>{e(d.name)}</small>", e(kind), e(d.grain), f"{verified} of {len(mine)} verified", status])
    link = '<p class="note screen">See the <a href="solution_diagram.html">solution diagram</a> for the data flow.</p>'
    return f"<section><h2>What is being built</h2>{_table(['Object', 'Type', 'Level of detail', 'Requirements', 'Status'], rows)}{link}</section>"


def _quality(r: Report) -> str:
    left = _table(["Measure", "Value", "Meaning"], [[f"<b>{e(a)}</b>", e(b), e(c)] for a, b, c in r.quality], "measures") if r.quality else "<p>No figures yet.</p>"
    right = '<ul class="list">' + "".join(f"<li><b>{e(a)}.</b> {e(b)}</li>" for a, b in r.watch) + "</ul>" if r.watch else "<p>Nothing to report.</p>"
    return f'<section class="two"><div><h2>Quality and rework</h2>{left}</div><div><h2>Accepted or not proven</h2>{right}</div></section>'


def _requirement(state: State, r: Report, q: Requirement) -> str:
    stage = r.stage[q.id]
    tests = [t for t in state.tests.values() if q.id in t.requirement_ids]
    failed = any(t.result and t.result.status == "fail" for t in tests)
    label = "Accepted without a test" if q.id in r.waived else "Test failed" if failed and stage == "built" else STAGE_LABEL[stage]
    text = q.field_name if q.type == "field" and q.statement == f"Show {q.field_name}." else q.statement
    return (
        f'<tr data-stage="{stage}"><td>{e(q.id)}</td><td>{e(q.type.capitalize())}</td><td>{e(text)}</td><td>{e(q.item_id or q.decision_id or "")}</td>'
        f'<td>{e(", ".join(r.objects.get(q.id, [])) or "–")}</td><td><span class="stage"><i class="{"failed" if label == "Test failed" else stage}"></i>{label}</span></td></tr>'
    )


def _requirements(state: State, r: Report) -> str:
    if not r.requirements:
        return ""
    rows = "".join(_requirement(state, r, q) for q in r.requirements)
    options = "".join(f'<option value="{s}">{STAGE_LABEL[s]}</option>' for s in STAGES)
    head = "".join(f'<th scope="col">{h}</th>' for h in ("ID", "Type", "Requirement", "FSD item", "Object", "Status"))
    return (
        f'<section><h2>Requirements</h2><div class="filters screen"><label>Search <input type="search" id="find"></label>'
        f'<label>Status <select id="stage"><option value="">All</option>{options}</select></label><output id="shown">{len(r.requirements):,} requirements</output></div>'
        f'<div class="scroll"><table id="requirements"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div></section>'
    )


def _method(r: Report) -> str:
    credit = ", ".join(f"{CREDIT[s]}% when {STAGE_LABEL[s].lower()}" for s in STAGES)
    return (
        '<section class="method"><h2>How the figures are calculated</h2><ul class="list">'
        f"<li><b>Progress.</b> Each requirement counts {credit}. Work in progress earns nothing, and FSD items that nobody has read yet count as 0%. The result is rounded down.</li>"
        f"<li><b>Health.</b> Action required: a failed test, or a blocking question open for {OLD_QUESTION_DAYS} days or more. Needs attention: any other blocking question, "
        "a failed design check, a missing new approval, a view that differs from the design, or a test to repeat. Health does not judge the schedule, because no target date is recorded.</li>"
        "<li><b>Progress over time.</b> Scope shows the requirements known at that time. The other lines show when the results that are valid today were reached, so repeated work appears at its latest date.</li>"
        f"<li><b>Source.</b> The dsp-spec project state on {_day(r.at, True)}. No figure is entered by hand or written by the AI agent.</li></ul></section>"
    )


def status_report(state: State, r: Report) -> str:
    fsd = next((d for d in state.documents if d.kind == "fsd"), None)
    source = f" · Specification version {fsd.version}" if fsd else ""
    body = [
        f'<header><p>Status report · {_day(r.at, True)}{source}</p><h1>{e(r.name)}</h1><p class="lead">{e(_headline(r))}</p></header>',
        _summary(r), _phases(r), _news(r), f'<section class="two">{_funnel(r)}{_burnup(r.history)}</section>', _pending(r),
        _sections(state, r), _views(state, r), _quality(r), _requirements(state, r), _method(r),
    ]  # fmt: skip
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{e(r.name)}: status report</title><style>{STYLE}</style></head><body><main>\n" + "\n".join(filter(None, body)) + f"\n</main><script>{SCRIPT}</script></body></html>\n"
    )


STYLE = """
:root{color-scheme:light;--page:#fff;--ink:#191919;--soft:#5c5c5c;--line:#e2e2e2;--axis:#c2c2c2;--track:#ededed;--captured:#a9adb3;--open:#dcdee1;
--designed:#84b9f3;--built:#257de0;--verified:#0f4a96;--good:#0a7a1c;--attention:#8a5a00;--action:#c22a2b;--goodbg:#e6f5e8;--attentionbg:#fdf1d6;--actionbg:#fbe6e6}
@media screen and (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#191919;--ink:#efefef;--soft:#a6a6a6;--line:#353535;--axis:#575757;--track:#2c2c2c;
--captured:#7c8087;--open:#44474c;--designed:#1757ac;--built:#338ced;--verified:#9dc8f7;--good:#62cf66;--attention:#fbc04a;--action:#ff8b8b;
--goodbg:#17301a;--attentionbg:#362a10;--actionbg:#3d1c1c}}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1120px;margin:0 auto;padding:40px clamp(16px,4vw,40px) 64px}header{padding-bottom:28px;border-bottom:3px solid var(--verified)}
header p{margin:0;color:var(--soft)}h1{font-size:34px;line-height:1.15;margin:6px 0 10px;letter-spacing:-.01em;text-wrap:balance}
header .lead{font-size:18px;color:var(--ink);max-width:68ch}h2{font-size:18px;line-height:1.3;margin:0 0 14px}section{margin-top:44px}
h3{font-size:15px;margin:22px 0 4px}h3 span{font-weight:400;color:var(--soft);margin-left:6px}p{margin:0 0 10px}small{display:block;font-size:13px;color:var(--soft);font-weight:400}
.note{color:var(--soft);font-size:13.5px;margin:10px 0 0}a{color:var(--built)}.summary,.two{display:grid;gap:44px}.summary{grid-template-columns:minmax(220px,1fr) 2fr;margin-top:30px}
.two{grid-template-columns:1fr 1fr}.two>*,.summary>*{min-width:0}.hero{font-size:72px;font-weight:650;line-height:1;margin:0 0 16px;letter-spacing:-.03em}
.meter,.bar{background:var(--track);border-radius:4px;overflow:hidden}.meter{height:10px}.meter span,.bar span{display:block;height:100%;border-radius:0 4px 4px 0}.meter span{background:var(--verified)}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;vertical-align:top;padding:9px 14px 9px 0;border-bottom:1px solid var(--line)}
thead th{color:var(--soft);font-weight:600;font-size:13px;white-space:nowrap}.plain th{font-weight:600;white-space:nowrap}.scroll{overflow-x:auto}
.measures td:nth-child(2),#requirements td:first-child,#requirements td:nth-child(4){white-space:nowrap}.pending th:nth-child(n+2),.pending td:nth-child(n+2){width:130px;white-space:nowrap}.numbers td,.figure{font-variant-numeric:tabular-nums}
.badge{display:inline-flex;align-items:center;gap:6px;padding:1px 9px 1px 7px;border-radius:5px;font-size:13px;font-weight:600;white-space:nowrap;color:var(--soft);background:var(--track)}
.badge i{font-style:normal}.badge.good{color:var(--good);background:var(--goodbg)}.badge.attention{color:var(--attention);background:var(--attentionbg)}.badge.action{color:var(--action);background:var(--actionbg)}
.track{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(7,1fr);gap:4px}.track li{border-top:6px solid var(--track);padding:10px 8px 0 0;font-size:13px}
.track b{display:block;font-size:14px;overflow-wrap:anywhere}.track span{color:var(--soft)}.track .done{border-color:var(--verified)}.track .current{border-color:var(--built)}.track .current span{color:var(--ink);font-weight:600}
.track .ahead b{color:var(--soft);font-weight:500}.rows{display:grid;gap:16px}.row{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(0,1.6fr) 84px;gap:14px;align-items:center}
.row b{font-size:14px;font-weight:600;overflow-wrap:anywhere}.wide{gap:12px}.wide .row{grid-template-columns:minmax(0,1.3fr) minmax(0,2.4fr) 104px}.figure{text-align:right;font-weight:600;font-size:14px}
.bar{height:16px}.stack{display:flex;gap:2px;height:12px}.stack span{border-radius:2px;min-width:3px;flex-basis:0}
span.captured,.legend .captured,.stage .captured{background:var(--captured)}span.open,.legend .open{background:var(--open)}span.designed,.legend .designed,.stage .designed{background:var(--designed)}
span.built,.legend .built,.stage .built{background:var(--built)}span.verified,.legend .verified,.stage .verified{background:var(--verified)}.stage .failed{background:var(--action)}.legend .scope{background:var(--captured)}
.legend{display:flex;flex-wrap:wrap;gap:6px 18px;list-style:none;margin:0 0 14px;padding:0;font-size:13px;color:var(--soft)}.legend i,.stage i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px}
.stage{white-space:nowrap}.list{margin:0;padding-left:18px}.list li{margin-bottom:7px;max-width:85ch}.chart{position:relative}.chart svg{display:block;width:100%;height:auto;overflow:visible}
.chart text{fill:var(--soft);font-size:12px;font-variant-numeric:tabular-nums}.grid{stroke:var(--line)}.base{stroke:var(--axis)}.line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.line.scope{stroke:var(--captured)}.line.designed{stroke:var(--designed)}.line.built{stroke:var(--built)}.line.verified{stroke:var(--verified)}
.dot{stroke:var(--page);stroke-width:2}.dot.scope{fill:var(--captured)}.dot.designed{fill:var(--designed)}.dot.built{fill:var(--built)}.dot.verified{fill:var(--verified)}.cross{stroke:var(--axis)}
.tip{position:absolute;top:0;pointer-events:none;background:var(--page);border:1px solid var(--axis);border-radius:6px;padding:7px 10px;font-size:13px;white-space:pre;font-variant-numeric:tabular-nums}
details{margin-top:12px;font-size:13.5px}summary{cursor:pointer;color:var(--soft)}details .scroll{max-height:260px;overflow:auto}
.filters{display:flex;flex-wrap:wrap;gap:12px 20px;align-items:center;margin-bottom:10px;font-size:14px}.filters input,.filters select{font:inherit;color:inherit;background:var(--page);border:1px solid var(--axis);border-radius:5px;padding:5px 8px;margin-left:6px;max-width:100%}
.filters output{color:var(--soft)}:focus-visible{outline:2px solid var(--built);outline-offset:2px}.method{border-top:1px solid var(--line);padding-top:22px;font-size:13.5px;color:var(--soft)}.method h2{font-size:15px;color:var(--ink)}
@media screen and (max-width:820px){.summary,.two{grid-template-columns:minmax(0,1fr);gap:34px}.track{grid-template-columns:1fr}.track li{border-top:0;border-left:6px solid var(--track);padding:2px 0 8px 12px}
.row,.wide .row{grid-template-columns:minmax(0,1fr) auto;gap:4px 12px}.row>:nth-child(2){grid-row:2;grid-column:1/-1}h1{font-size:28px}}
@media print{@page{size:A4;margin:14mm}body{font-size:11.5px}main{max-width:none;padding:0}.screen{display:none}section{margin-top:24px}.summary,.two{gap:26px}h1{font-size:26px}.hero{font-size:54px}
table{font-size:11px}th,td{padding:5px 8px 5px 0}small{font-size:10.5px}.track b{font-size:11.5px}.track li{font-size:10.5px}h2,h3{break-after:avoid}tr,.row,.track,.chart,.summary{break-inside:avoid}thead{display:table-header-group}
.scroll{overflow:visible}*{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""

SCRIPT = """
(function(){var find=document.getElementById('find'),stage=document.getElementById('stage');
if(find){var rows=[].slice.call(document.querySelectorAll('#requirements tbody tr')),shown=document.getElementById('shown');
var run=function(){var q=find.value.trim().toLowerCase(),n=0;rows.forEach(function(r){var ok=(!stage.value||r.dataset.stage===stage.value)&&r.textContent.toLowerCase().indexOf(q)>=0;r.hidden=!ok;n+=ok});
shown.textContent=n.toLocaleString('en')+(n===1?' requirement':' requirements')};find.addEventListener('input',run);stage.addEventListener('change',run)}
var svg=document.getElementById('burnup');if(!svg)return;var d=JSON.parse(document.getElementById('burnup-data').textContent),tip=svg.parentNode.querySelector('.tip'),line=svg.querySelector('.cross');
var hide=function(){tip.hidden=true;line.style.display='none'};svg.addEventListener('pointerleave',hide);
svg.addEventListener('pointermove',function(ev){var box=svg.getBoundingClientRect(),x=(ev.clientX-box.left)*d.width/box.width,last=d.points.length-1;
var n=Math.max(0,Math.min(last,Math.round((x-d.left)/(d.right-d.left)*last))),p=d.points[n],at=d.left+(d.right-d.left)*n/last;
line.style.display='';line.setAttribute('x1',at);line.setAttribute('x2',at);tip.hidden=false;
tip.textContent=p[0]+'\\nIn scope '+p[1]+'\\nDesigned '+p[2]+'\\nBuilt '+p[3]+'\\nVerified '+p[4];
var px=at*box.width/d.width;tip.style.left=(px>box.width/2?px-tip.offsetWidth-12:px+12)+'px'})})();
"""
