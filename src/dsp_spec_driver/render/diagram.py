"""Layered SVG diagrams without external libraries, plus a Mermaid version."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import escape

from .. import models as m
from ..analysis import inputs
from ..state import State
from .sheets import TYPE_LABEL, node_rows

WIDTH, GAP_X, GAP_Y, ROW, HEAD = 270, 110, 26, 18, 48


@dataclass
class Card:
    id: str
    title: str
    subtitle: str
    kind: str  # CSS class: source, reused, new, or node
    column: int
    facts: list[tuple[str, str]] = field(default_factory=list)
    ports: list[str] = field(default_factory=list)  # one line per incoming edge
    x: float = 0
    y: float = 0

    @property
    def height(self) -> float:
        return HEAD + ROW * (len(self.facts) + len(self.ports)) + (12 if self.facts or self.ports else 4)

    def port_y(self, index: int) -> float:
        if not self.ports:
            return self.y + 24
        return self.y + HEAD + ROW * (len(self.facts) + index) + ROW / 2


@dataclass
class Edge:
    source: str
    target: str
    port: int
    dashed: bool = False


def layout(cards: list[Card], edges: list[Edge], top: float = 0) -> tuple[float, float, dict[int, list[tuple[float, float]]]]:
    """Place cards in columns. Long edges get a free lane in every column they cross. Returns the size and lanes."""
    by_id = {c.id: c for c in cards}
    columns: dict[int, list[str]] = {}
    height: dict[str, float] = {}
    for c in cards:
        columns.setdefault(c.column, []).append(c.id)
        height[c.id] = c.height
    links: list[tuple[str, str]] = []
    lanes: dict[int, list[str]] = {}
    for n, e in enumerate(edges):
        previous = e.source
        for column in range(by_id[e.source].column + 1, by_id[e.target].column):
            lane = f"lane:{n}:{column}"
            columns.setdefault(column, []).append(lane)
            height[lane] = 4
            links.append((previous, lane))
            lanes.setdefault(n, []).append(lane)
            previous = lane
        links.append((previous, e.target))

    order = sorted(columns)
    for sweep in range(12):  # reduce crossings by averaging the neighbours' positions
        forward = sweep % 2 == 0
        sequence = order[1:] if forward else order[-2::-1]
        for column in sequence:
            place = {i: n / max(1, len(columns[c]) - 1) for c in order for n, i in enumerate(columns[c])}

            def weight(i: str, place: dict[str, float] = place, forward: bool = forward) -> float:
                near = [place[a if forward else b] for a, b in links if (b if forward else a) == i]
                return sum(near) / len(near) if near else place[i]

            columns[column].sort(key=weight)

    totals = {c: sum(height[i] for i in ids) + GAP_Y * (len(ids) - 1) for c, ids in columns.items()}
    tallest = max(totals.values(), default=0)
    y: dict[str, float] = {}
    for n, column in enumerate(order):
        cursor = top + (tallest - totals[column]) / 2
        for i in columns[column]:
            y[i] = cursor
            cursor += height[i] + GAP_Y
            if i in by_id:
                by_id[i].x, by_id[i].y = n * (WIDTH + GAP_X), y[i]
    x_of = {column: float(n * (WIDTH + GAP_X)) for n, column in enumerate(order)}
    points = {n: [(x_of[int(lane.rsplit(":", 1)[1])], y[lane] + 2) for lane in ids] for n, ids in lanes.items()}
    return max(0, len(order) * (WIDTH + GAP_X) - GAP_X), top + tallest, points


def _clip(text: str, chars: int) -> str:
    return text if len(text) <= chars else text[: chars - 1] + "…"


def draw(cards: list[Card], edges: list[Edge], headers: dict[int, str] | None = None, label: str = "Diagram") -> str:
    width, height, lanes = layout(cards, edges, 34 if headers else 0)
    by_id = {c.id: c for c in cards}
    # A unique marker name avoids clashes when several diagrams share a page.
    marker = "a" + re.sub(r"\W", "", label)
    out = [
        f'<svg viewBox="-8 -4 {width + 16:.0f} {height + 12:.0f}" width="{width + 16:.0f}" role="img" aria-label="{escape(label)}">',
        f'<defs><marker id="{marker}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">'
        '<path d="M0 0L8 4L0 8z" class="tip"/></marker></defs>',
    ]
    columns = sorted({c.column for c in cards})
    for column, text in (headers or {}).items():
        if column in columns:
            x = next(c.x for c in cards if c.column == column)
            out.append(f'<text x="{x:.0f}" y="14" class="layer">{escape(_clip(text, 38))}</text>')
    for n, e in enumerate(edges):
        a, b = by_id[e.source], by_id[e.target]
        x, y = a.x + WIDTH, a.y + 24
        path = f"M{x:.1f} {y:.1f}"
        for lane_x, lane_y in lanes.get(n, []):
            middle = (x + lane_x) / 2
            path += f"C{middle:.1f} {y:.1f} {middle:.1f} {lane_y:.1f} {lane_x:.1f} {lane_y:.1f}H{lane_x + WIDTH:.1f}"
            x, y = lane_x + WIDTH, lane_y
        end_y, middle = b.port_y(e.port), (x + b.x) / 2
        path += f"C{middle:.1f} {y:.1f} {middle:.1f} {end_y:.1f} {b.x - 1:.1f} {end_y:.1f}"
        out.append(f'<path d="{path}" class="edge{" dashed" if e.dashed else ""}" marker-end="url(#{marker})"/>')
    for c in cards:
        out.append(f'<g class="card {c.kind}" transform="translate({c.x:.1f} {c.y:.1f})"><title>{escape(c.title)}</title>')
        out.append(f'<rect width="{WIDTH}" height="{c.height:.0f}" rx="7" class="box"/><rect width="5" height="{c.height:.0f}" rx="2.5" class="bar"/>')
        out.append(f'<text x="16" y="21" class="title">{escape(_clip(c.title, 31))}</text>')
        out.append(f'<text x="16" y="38" class="sub">{escape(_clip(c.subtitle, 42))}</text>')
        y = HEAD + 13
        for name, value in c.facts:
            out.append(f'<text x="16" y="{y}" class="fact"><title>{escape(value)}</title><tspan class="name">{escape(name)}</tspan> {escape(_clip(value, 40 - len(name)))}</text>')
            y += ROW
        for port in c.ports:
            out.append(f'<text x="16" y="{y}" class="port"><title>{escape(port)}</title>{escape(_clip(port, 41))}</text>')
            y += ROW
        out.append("</g>")
    out.append("</svg>")
    return "\n".join(out)


STYLE = """
:root{color-scheme:light dark;--bg:#fafbfc;--panel:#fff;--ink:#1b2430;--soft:#566273;--line:#d5dbe3;--edge:#7b8798;
--source:#6b7686;--reused:#0f7b5f;--new:#1f5fbf;--node:#1f5fbf}
@media(prefers-color-scheme:dark){:root{--bg:#12161c;--panel:#1b2129;--ink:#e8edf3;--soft:#a3afbd;--line:#333d49;--edge:#8290a2;
--source:#9aa6b5;--reused:#4cc79f;--new:#79aef5;--node:#79aef5}}
*{box-sizing:border-box}body{margin:0;padding:28px clamp(16px,3vw,44px) 60px;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,"Segoe UI",sans-serif}h1{font-size:25px;margin:0 0 4px}h2{font-size:19px;margin:44px 0 10px}
h3{font-size:15px;margin:22px 0 8px}p{margin:4px 0 14px;max-width:75ch;color:var(--soft)}
.scroll{overflow-x:auto;padding:16px;border:1px solid var(--line);border-radius:10px;background:var(--panel)}
svg{display:block;font-family:inherit}svg text{fill:var(--ink);font-size:12px}
.box{fill:var(--panel);stroke:var(--line)}.source .bar{fill:var(--source)}.reused .bar{fill:var(--reused)}
.new .bar,.node .bar{fill:var(--new)}svg .title{font-weight:650;font-size:13px}svg .sub,svg .name{fill:var(--soft)}
svg .sub{font-size:11.5px}svg .port{font-size:11.5px}svg .layer{font-weight:650;fill:var(--soft);font-size:13px}
.edge{fill:none;stroke:var(--edge);stroke-width:1.4}.dashed{stroke-dasharray:5 4}.tip{fill:var(--edge)}
.legend{display:flex;flex-wrap:wrap;gap:8px 22px;margin:14px 0;padding:0;list-style:none;color:var(--soft);font-size:13.5px}
.legend i{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:7px;vertical-align:-1px}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{text-align:left;vertical-align:top;padding:7px 10px;
border-bottom:1px solid var(--line)}th{color:var(--soft);font-weight:600;white-space:nowrap}
@media print{body{padding:0}.scroll{overflow:visible;border:0}}
"""


def page(title: str, body: str) -> str:
    return (
        f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head><body>\n{body}\n</body></html>\n"
    )


def html_table(headers: list[str], rows: list[list[object]]) -> str:
    head = "".join(f"<th>{escape(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(c)) or '-'}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


# --- the solution ---

SHORT = {"MANY": "N", "ONE": "1", "EXACT ONE": "exactly 1"}


def short_cardinality(value: str) -> str:
    return ":".join(SHORT[v] for v in value.split(" TO "))


def source_roles(obj: m.DesignObject) -> list[tuple[str, str]]:
    """(source object, how it is combined) for each source node of an object."""
    by_name = {n.name: n for n in obj.nodes}

    def sources_below(name: str) -> list[str]:
        node = by_name.get(name)
        if node is None:
            return []
        return [name] if isinstance(node, m.SourceNode) else [s for i in inputs(node) for s in sources_below(i)]

    role: dict[str, str] = {}
    for node in obj.nodes:  # build order: an inner join is seen before an outer one
        if isinstance(node, m.JoinNode):
            for s in sources_below(node.right):
                role.setdefault(s, f"{node.join_type} join {short_cardinality(node.cardinality)}")
        elif isinstance(node, m.UnionNode):
            for i in node.inputs:
                for s in sources_below(i.node):
                    role.setdefault(s, "union all" if node.all else "union")
    return [(n.object, role.get(n.name, "base")) for n in obj.nodes if isinstance(n, m.SourceNode)]


def solution(state: State) -> tuple[list[Card], list[Edge], dict[int, str]]:
    read = {n.object for d in state.designs.values() for n in d.nodes if isinstance(n, m.SourceNode)}
    read |= {a.target for d in state.designs.values() for a in d.associations}
    depth: dict[str, int] = {}

    def level(name: str, path: tuple[str, ...] = ()) -> int:
        if name not in state.designs or name in path:
            return 0
        if name not in depth:
            d = state.designs[name]
            below = [n.object for n in d.nodes if isinstance(n, m.SourceNode)] + [a.target for a in d.associations]
            depth[name] = 1 + max((level(b, (*path, name)) for b in below), default=0)
        return depth[name]

    cards, edges = [], []
    for name, (o, evidence) in state.reused.items():
        if name in read:
            keys = ", ".join(c.name for c in o.columns if c.key) or "not recorded"
            seen = "reused" if evidence.status == "captured" else "reused, not verified"
            kind = "source" if "table" in o.type.lower() else "reused"
            cards.append(Card(name, name, f"{o.type}, {seen}", kind, 0, [("Space", o.space), ("Keys", keys)]))
    known = {c.id for c in cards} | set(state.designs)
    headers: dict[int, list[str]] = {0: ["Sources and reused objects"]}
    for name, d in state.designs.items():
        roles = [r for r in source_roles(d) if r[0] in known]
        links = [a for a in d.associations if a.target in known]
        ports = [f"{r}: {s}" for s, r in roles] + [f"association: {a.target}" for a in links]
        column = level(name)
        usage = d.semantic_usage.replace("_", " ")
        kind = "analytic model" if d.type == "analytic_model" else f"graphical view, {usage}"
        cards.append(Card(name, name, f"new {kind}", "new", column, [("Grain", d.grain), ("Keys", ", ".join(d.keys) or "-")], ports))
        edges += [Edge(s, name, n) for n, (s, _) in enumerate(roles)]
        edges += [Edge(a.target, name, len(roles) + n, True) for n, a in enumerate(links)]
        layer = d.layer.replace("_", " ").capitalize()
        if layer not in headers.setdefault(column, []):
            headers[column].append(layer)
    return cards, edges, {c: ", ".join(h) for c, h in headers.items()}


def solution_page(state: State) -> str:
    cards, edges, headers = solution(state)
    if not state.designs:
        return page("Solution diagram", "<h1>Solution diagram</h1><p>No design objects yet.</p>")
    name = escape(state.store.setting("name"))
    legend = (
        '<ul class="legend"><li><i style="background:var(--source)"></i>Source table</li>'
        '<li><i style="background:var(--reused)"></i>Reused view or model</li><li><i style="background:var(--new)"></i>New object</li>'
        "<li>Solid line: data flow</li><li>Dashed line: association</li><li>N:1 means many rows match one row</li></ul>"
    )
    rows: list[list[object]] = [
        [d.name, d.business_name, d.layer, d.space, d.grain, ", ".join(d.keys), "; ".join(f"{s} ({r})" for s, r in source_roles(d))]
        for d in state.designs.values()
    ]
    body = (
        f"<h1>{name}: solution diagram</h1><p>{len(state.designs)} new object(s), {len(cards) - len(state.designs)} reused.</p>{legend}"
        f'<div class="scroll">{draw(cards, edges, headers, "Solution diagram")}</div><h2>New objects</h2>'
        + html_table(["Object", "Business name", "Layer", "Space", "Grain", "Keys", "Sources"], rows)
    )
    return page(f"{state.store.setting('name')}: solution diagram", body)


def view_flow(state: State, obj: m.DesignObject) -> str:
    """The nodes of one view, laid out like the graphical editor."""
    analysis = state.analyses[obj.name]
    rules = {str(r[1]): str(r[4]) for r in node_rows(obj, analysis)}
    column: dict[str, int] = {}
    cards, edges = [], []
    for step, node in enumerate(obj.nodes, 1):
        column[node.name] = 1 + max((column.get(i, 0) for i in inputs(node)), default=-1)
        parts = [p.strip() for p in re.split(r"(?<=\w)\. |; ", rules[node.name]) if p.strip()]
        facts = [("", p) for p in parts[:4]]
        cards.append(Card(node.name, f"{step}. {node.name}", TYPE_LABEL[node.type], "source" if node.type == "source" else "node", column[node.name], facts))
        edges += [Edge(i, node.name, 0) for i in inputs(node) if i in column]
    last = obj.nodes[-1].name
    exposed = sum(c.exposed for c in obj.columns)
    cards.append(Card("(output)", obj.name, "Output", "reused", column[last] + 1, [("Fields", f"{exposed} exposed"), ("Keys", ", ".join(obj.keys) or "-")]))
    edges.append(Edge(last, "(output)", 0))
    return draw(cards, edges, None, f"Nodes of {obj.name}")


def mermaid(state: State) -> str:
    cards, edges, headers = solution(state)
    ids = {c.id: f"n{n}" for n, c in enumerate(cards)}

    def safe(text: str) -> str:
        return re.sub(r"[^\w ,.:()/=-]", " ", text)

    lines = ["flowchart LR"]
    for column, title in sorted(headers.items()):
        lines.append(f'  subgraph c{column}["{safe(title)}"]')
        for c in cards:
            if c.column == column:
                facts = "".join(f"<br/>{name}: {safe(_clip(value, 60))}" for name, value in c.facts)
                lines.append(f'    {ids[c.id]}["{safe(c.title)}<br/>{safe(c.subtitle)}{facts}"]:::{c.kind}')
        lines.append("  end")
    by_id = {c.id: c for c in cards}
    for e in edges:
        text = safe(by_id[e.target].ports[e.port].split(":")[0] if e.dashed else by_id[e.target].ports[e.port].rsplit(": ", 1)[0])
        lines.append(f"  {ids[e.source]} {'-.' if e.dashed else '--'} \"{text}\" {'.->' if e.dashed else '-->'} {ids[e.target]}")
    lines += [
        "  classDef source stroke:#6b7686,stroke-width:2px",
        "  classDef reused stroke:#0f7b5f,stroke-width:2px",
        "  classDef new stroke:#1f5fbf,stroke-width:2px",
    ]
    return "\n".join(lines)
