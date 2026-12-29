"""Node sheets: one table per graphical view, in build order, for the person using the graphical editor."""

from __future__ import annotations

from .. import models as m
from ..analysis import Analysis
from ..state import State
from ..store import DriverError

TYPE_LABEL = {
    "source": "Source", "join": "Join", "union": "Union", "filter": "Filter", "projection": "Projection",
    "calculated": "Calculated Columns", "aggregation": "Aggregation",
}  # fmt: skip


def cell(text: object) -> str:
    """Make document text safe inside a Markdown table cell."""
    value = str(text).replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;").replace("\n", " ")
    return value or "-"


def table(headers: list[str], rows: list[list[object]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(cell(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def _fields(names: list[str], limit: int | None = 25) -> str:
    if limit and len(names) > limit:
        return ", ".join(names[:limit]) + f" and {len(names) - limit} more, unchanged"
    return ", ".join(names)


def node_rows(obj: m.DesignObject, analysis: Analysis) -> list[list[object]]:
    """Step, node, type, input, rules, fields out."""
    rows: list[list[object]] = []
    for step, node in enumerate(obj.nodes, 1):
        out = list(analysis.shapes[node.name].columns) if node.name in analysis.shapes else []
        if isinstance(node, m.SourceNode):
            info = analysis.sources.get(node.name)
            place = f"{info.space}, {info.kind} object" if info else "not recorded"
            source, rule, fields = "-", f"Add {node.object} ({place})", _fields(out)
        elif isinstance(node, m.JoinNode):
            source = f"Left: {node.left}. Right: {node.right}"
            pairs = " AND ".join(f"{node.left}.{p.left} = {node.right}.{p.right}" for p in node.on) or "no condition"
            rule = f"{node.join_type.upper()} JOIN. {pairs}. Cardinality: {node.cardinality}"
            if dropped := analysis.dropped.get(node.name):
                rule += f". Leave out the duplicate right-side columns: {', '.join(dropped)}"
            fields = _fields(out)
        elif isinstance(node, m.UnionNode):
            source = ", ".join(i.node for i in node.inputs)
            maps = "; ".join(f"{i.node}: " + ", ".join(f"{c} to {t}" for t, c in i.columns.items()) for i in node.inputs)
            rule, fields = f"{'UNION ALL' if node.all else 'UNION (removes duplicates)'}. {maps}", _fields(out, None)
        elif isinstance(node, m.FilterNode):
            source, rule, fields = node.input, f"Expression: {node.expression}", "Same as input"
        elif isinstance(node, m.ProjectionNode):
            renames = [f"{c.column} to {c.rename_to}" for c in node.columns if c.rename_to and c.rename_to != c.column]
            source, fields = node.input, _fields(out, None)
            rule = "Keep only the listed fields" + (f". Rename: {', '.join(renames)}" if renames else "")
        elif isinstance(node, m.CalculatedNode):
            source = node.input
            rule = "; ".join(f"{c.name} [{c.type}] = {c.expression}" for c in node.columns)
            fields = "Same as input, plus " + ", ".join(c.name for c in node.columns)
        else:
            source, fields = node.input, _fields(out, None)
            rule = "; ".join(f"{a.function.upper()}({a.column})" for a in node.aggregations)
            rule += f". Group by: {', '.join(node.group_by) or 'nothing'}"
            rule += f". Having: {node.having}" if node.having else ""
        rows.append([step, node.name, TYPE_LABEL[node.type], source, rule, fields])
    return rows


def origin(obj: m.DesignObject, analysis: Analysis, column: str) -> str:
    """Where an output column comes from, down to the source object or the formula."""
    by_name = {n.name: n for n in obj.nodes}

    def follow(node: m.Node | None, name: str) -> str:
        if node is None:
            return "unknown"
        if isinstance(node, m.SourceNode):
            return f"{node.object}.{name}"
        if isinstance(node, m.JoinNode):
            side = node.left if name in analysis.shapes[node.left].columns else node.right
            return follow(by_name.get(side), name)
        if isinstance(node, m.UnionNode):
            return " / ".join(follow(by_name.get(i.node), i.columns[name]) for i in node.inputs if name in i.columns)
        if isinstance(node, m.ProjectionNode):
            source = next((c.column for c in node.columns if (c.rename_to or c.column) == name), name)
            return follow(by_name.get(node.input), source)
        if isinstance(node, m.CalculatedNode):
            formula = next((c.expression for c in node.columns if c.name == name), None)
            return f"= {formula}" if formula else follow(by_name.get(node.input), name)
        if isinstance(node, m.AggregationNode):
            function = next((a.function.upper() for a in node.aggregations if a.column == name), None)
            inner = follow(by_name.get(node.input), name)
            return f"{function}({inner.removeprefix('= ')})" if function else inner
        return follow(by_name.get(node.input), name)

    return follow(obj.nodes[-1], column)


def traced(state: State, refs: list[str]) -> str:
    """Requirement IDs with their FSD item, such as 'R-004 (S03.02)'."""
    out = []
    for ref in refs:
        r = state.requirements.get(ref)
        out.append(f"{ref} ({r.item_id or r.decision_id})" if r else ref)
    return ", ".join(out)


def column_rows(state: State, obj: m.DesignObject) -> list[list[object]]:
    analysis = state.analyses[obj.name]
    return [
        [n, c.name, c.business_name, c.type, c.role, "Yes" if c.name in obj.keys else "", "Yes" if c.exposed else "No",
         origin(obj, analysis, c.name), traced(state, c.mapped_to)]
        for n, c in enumerate(obj.columns, 1)
    ]  # fmt: skip


NODE_HEADERS = ["Step", "Node", "Type", "Input", "Rules", "Fields out"]
COLUMN_HEADERS = ["#", "Technical name", "Business name", "Type", "Role", "Key", "Exposed", "Comes from", "FSD trace"]


def output_settings(state: State, obj: m.DesignObject) -> list[list[object]]:
    rows: list[list[object]] = [
        ["Technical name", obj.name],
        ["Business name", obj.business_name],
        ["Space and layer", f"{obj.space}, {obj.layer}"],
        ["Semantic usage", obj.semantic_usage.replace("_", " ").title()],
        ["Grain", obj.grain],
        ["Keys", ", ".join(obj.keys) or "-"],
    ]
    for p in obj.parameters:
        rows.append(["Input parameter", f"{p.name} [{p.type}]" + (f", default {p.default}" if p.default else "")])
    for a in obj.associations:
        rows.append(["Association", f"{a.name}: {a.kind} {a.target}, " + ", ".join(f"{p.left} = {p.right}" for p in a.on)])
    rows.append(["Persistence", "Persist the view data" if obj.persisted else "Do not persist"])
    if obj.data_access_control:
        rows.append(["Data access control", obj.data_access_control])
    return rows


def node_sheet(state: State, name: str) -> str:
    obj = state.designs.get(name)
    if not obj:
        raise DriverError(f"Design object '{name}' does not exist.")
    hidden = [c.name for c in obj.columns if not c.exposed]
    note = f"\n\nNot exposed, needed for keys or joins only: {', '.join(hidden)}." if hidden else ""
    return "\n\n".join([
        f"### {obj.name}",
        "**1. Nodes, in build order**",
        table(NODE_HEADERS, node_rows(obj, state.analyses[name])),
        "**2. Output node settings**",
        table(["Setting", "Value"], output_settings(state, obj)),
        "**3. Output fields**",
        table(COLUMN_HEADERS, column_rows(state, obj)) + note,
    ])  # fmt: skip


def reference_sql(obj: m.DesignObject, analysis: Analysis) -> str:
    """SQL that returns the same result, for tests and review. One WITH block per node."""

    def q(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def names(node: str) -> str:
        return ", ".join(q(c) for c in analysis.shapes[node].columns) or "*"

    blocks = []
    for node in obj.nodes:
        if isinstance(node, m.SourceNode):
            info = analysis.sources.get(node.name)
            place = f"{q(info.space)}.{q(node.object)}" if info else q(node.object)
            sql = f"SELECT {names(node.name)} FROM {place}"
        elif isinstance(node, m.JoinNode):
            left, right = analysis.shapes[node.left].columns, analysis.shapes[node.right].columns
            columns = [f"l.{q(c)}" for c in left] + [f"r.{q(c)}" for c in right if c not in left]
            on = " AND ".join(f"l.{q(p.left)} = r.{q(p.right)}" for p in node.on)
            kind = "FULL OUTER" if node.join_type == "full" else node.join_type.upper()
            sql = f"SELECT {', '.join(columns)} FROM {q(node.left)} l {kind} JOIN {q(node.right)} r" + (f" ON {on}" if on else "")
        elif isinstance(node, m.UnionNode):
            parts = [f"SELECT {', '.join(f'{q(c)} AS {q(t)}' for t, c in i.columns.items())} FROM {q(i.node)}" for i in node.inputs]
            sql = (" UNION ALL " if node.all else " UNION ").join(parts)
        elif isinstance(node, m.FilterNode):
            sql = f"SELECT {names(node.name)} FROM {q(node.input)} WHERE {node.expression}"
        elif isinstance(node, m.ProjectionNode):
            sql = f"SELECT {', '.join(f'{q(c.column)} AS {q(c.rename_to or c.column)}' for c in node.columns)} FROM {q(node.input)}"
        elif isinstance(node, m.CalculatedNode):
            new = {c.name: c.expression for c in node.columns}
            columns = [q(c) for c in analysis.shapes[node.input].columns if c not in new]
            columns += [f"{e} AS {q(n)}" for n, e in new.items()]
            sql = f"SELECT {', '.join(columns)} FROM {q(node.input)}"
        else:
            totals = [
                f"{a.function.upper()}({'DISTINCT ' if a.function.upper() == 'COUNT' else ''}{q(a.column)}) AS {q(a.column)}"
                for a in node.aggregations
            ]  # fmt: skip
            group = [q(c) for c in node.group_by]
            sql = f"SELECT {', '.join(group + totals)} FROM {q(node.input)}"
            sql += f" GROUP BY {', '.join(group)}" if group else ""
            sql += f" HAVING {node.having}" if node.having else ""
        blocks.append(f"{q(node.name)} AS (\n  {sql}\n)")
    final = ", ".join(q(c.name) for c in obj.columns)
    return "WITH " + ",\n".join(blocks) + f"\nSELECT {final}\nFROM {q(obj.nodes[-1].name)}"
