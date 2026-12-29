"""Follow columns, keys and duplicated values through the nodes of a design object.

The result is used by the validators and by the build guide.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import models as m
from .sqlexpr import analyze, fixed_columns


@dataclass
class Shape:
    """What a node returns."""

    columns: dict[str, str | None] = field(default_factory=dict)  # name -> type, None when unknown
    keys: frozenset[str] | None = None  # columns that identify a row, None when not known
    repeated: set[str] = field(default_factory=set)  # columns whose values are duplicated by a join


@dataclass
class SourceInfo:
    name: str
    space: str
    kind: str  # "existing" or "new"
    columns: list[m.ObjectColumn]
    captured: bool = True
    semantic_usage: str | None = None
    layer: str | None = None


@dataclass
class Analysis:
    shapes: dict[str, Shape] = field(default_factory=dict)
    findings: list[m.Finding] = field(default_factory=list)
    sources: dict[str, SourceInfo] = field(default_factory=dict)  # node name -> source
    dropped: dict[str, list[str]] = field(default_factory=dict)  # join node -> duplicate columns left out
    used_parameters: set[str] = field(default_factory=set)

    @property
    def output(self) -> Shape:
        return list(self.shapes.values())[-1] if self.shapes else Shape()


def inputs(node: m.Node) -> list[str]:
    if isinstance(node, m.SourceNode):
        return []
    if isinstance(node, m.JoinNode):
        return [node.left, node.right]
    if isinstance(node, m.UnionNode):
        return [i.node for i in node.inputs]
    return [node.input]


def analyze_object(obj: m.DesignObjectIn, sources: dict[str, SourceInfo], allowed: set[str]) -> Analysis:
    """``allowed`` holds exceptions from approved decisions, such as 'window_function:VIEW.COLUMN'."""
    out = Analysis()

    def fail(rule: str, item: str, reason: str, action: str, warning: bool = False) -> None:
        out.findings.append(
            m.Finding(
                rule=rule,
                severity="warning" if warning else "error",
                item=f"{obj.name}.{item}",
                reason=reason,
                next_action=action,
            )
        )

    def expression(node: str, text: str, context: str, shape: Shape, label: str) -> list[str]:
        allow = f"window_function:{obj.name}.{label}" in allowed
        result = analyze(text, context, allow)  # type: ignore[arg-type]
        out.used_parameters.update(result.parameters)
        for p in result.problems:
            action = {
                "window_function": "Reach the same result with an aggregation in a separate stacked view joined back on"
                " its keys. If that is not possible, save a question for the user.",
                "subquery": "Move the inner query to its own view and join it, or save a question.",
                "sqlscript": "Rewrite it with graphical nodes, or save a question.",
                "aggregate": "Add an aggregation node, or use HAVING for a condition on a total.",
                "function": "Use a supported function, or save a question.",
                "syntax": "Correct the expression.",
            }[p.code]
            reason = p.text
            if p.code == "window_function":
                reason += (
                    " Project policy does not allow it without an approved decision."
                    if context == "calculated"
                    else " Datasphere does not allow it in this node."
                )
            fail(f"graphical.{p.code}", label, reason, action)
        for c in result.columns:
            if c not in shape.columns:
                fail("graphical.unknown_column", label, f"Column '{c}' does not exist in the input of node {node}.",
                     "Use a column of the input node. Names are case-sensitive.")  # fmt: skip
        for p_name in result.parameters:
            if p_name not in {p.name for p in obj.parameters}:
                fail("graphical.unknown_parameter", label, f"Parameter '{p_name}' is not declared.", "Declare the parameter.")
        return [c for c in result.columns if c in shape.columns]

    used: set[str] = set()
    for node in obj.nodes:
        if node.name in out.shapes:
            fail("graphical.duplicate_node", node.name, "Two nodes have the same name.", "Rename one of them.")
        missing = [i for i in inputs(node) if i not in out.shapes]
        if missing:
            fail("graphical.node_order", node.name, f"Input node(s) {missing} are not defined before this node.",
                 "List nodes in build order and check the names.")  # fmt: skip
            out.shapes[node.name] = Shape()
            continue
        for i in inputs(node):
            if i in used:
                fail("graphical.node_reused", node.name, f"Node '{i}' feeds more than one node.",
                     "Add the source again, or move the shared part to its own view.")  # fmt: skip
            used.add(i)
        out.shapes[node.name] = _apply(node, out, obj, sources, allowed, fail, expression)

    _structure(obj, out, fail)
    last = obj.nodes[-1].name
    for name in out.shapes:
        if name != last and name not in used:
            fail("graphical.unused_node", name, "The node is not connected to the output.", "Connect it or remove it.")
    for p in obj.parameters:
        if p.name not in out.used_parameters:
            fail("graphical.unused_parameter", p.name, "Datasphere rejects parameters that are never used.",
                 "Use the parameter in an expression or remove it.")  # fmt: skip
    return out


def _structure(obj: m.DesignObjectIn, out: Analysis, fail: object) -> None:
    assert callable(fail)
    by_name = {n.name: n for n in obj.nodes}

    def upstream_kinds(node: m.Node) -> list[str]:
        kinds: list[str] = []
        current = node
        while (ins := inputs(current)) and len(ins) == 1 and ins[0] in by_name and by_name[ins[0]] is not current:
            current = by_name[ins[0]]
            if current.type in {"source", "join", "union"} or len(kinds) > 60:
                break
            kinds.append(current.type)
        return kinds

    def has_union_before(node: m.Node, seen: frozenset[str] = frozenset()) -> bool:
        return any(
            by_name[i].type == "union" or has_union_before(by_name[i], seen | {i})
            for i in inputs(node)
            if i in by_name and i not in seen
        )

    for node in obj.nodes:
        if node.type in {"filter", "projection", "calculated", "aggregation"} and node.type in upstream_kinds(node):
            fail("graphical.one_per_source", node.name,
                 f"Only one {node.type} node is possible after each source or join.",
                 "Merge the two nodes, or move the later steps to a stacked view.")  # fmt: skip
        if node.type in {"join", "union"} and has_union_before(node):
            fail("graphical.after_union", node.name, "SAP advises that no other source is added after a union.",
                 "Join before the union, or put the union in its own view and stack this step on it.")  # fmt: skip
    if obj.type == "analytic_model":
        for node in obj.nodes:
            if node.type not in {"source", "filter", "calculated"}:
                fail("graphical.analytic_model_node", node.name, f"An analytic model has no {node.type} step.",
                     "Do this step in the fact view below the analytic model.")  # fmt: skip


def _apply(
    node: m.Node, out: Analysis, obj: m.DesignObjectIn, sources: dict[str, SourceInfo], allowed: set[str],
    fail: object, expression: object,
) -> Shape:  # fmt: skip
    assert callable(fail) and callable(expression)
    if isinstance(node, m.SourceNode):
        info = sources.get(node.object)
        if not info:
            fail("reuse.unknown_source", node.name,
                 f"'{node.object}' is neither a discovered object marked 'reuse' nor a saved design object.",
                 "Look it up with the Datasphere tools and call record_discovery, or save that design object first.")  # fmt: skip
            return Shape()
        if info.name == obj.name:
            fail("graphical.self_reference", node.name, "The object reads from itself.", "Correct the source.")
            return Shape()
        out.sources[node.name] = info
        if not info.columns:
            fail("reuse.columns_unknown", node.name, f"No columns are recorded for '{info.name}'.",
                 "Read its definition and record the columns, types and keys.")  # fmt: skip
        key_columns = frozenset(c.name for c in info.columns if c.key)
        return Shape({c.name: c.type for c in info.columns}, key_columns or None)

    if isinstance(node, m.JoinNode):
        return _join(node, out, obj, allowed, fail)

    if isinstance(node, m.UnionNode):
        columns: dict[str, str | None] = {}
        repeated: set[str] = set()
        expected = set(node.inputs[0].columns)
        for i in node.inputs:
            shape = out.shapes[i.node]
            if set(i.columns) != expected:
                fail("graphical.union_columns", node.name, f"Input '{i.node}' does not map the same union columns.",
                     "Map every union column in every input.")  # fmt: skip
            for target, column in i.columns.items():
                if column not in shape.columns:
                    fail("graphical.unknown_column", node.name, f"Column '{column}' does not exist in '{i.node}'.",
                         "Use an existing column.")  # fmt: skip
                    continue
                kind = shape.columns[column]
                first = columns.setdefault(target, kind)
                if family(first) and family(kind) and family(first) != family(kind):
                    fail("graphical.union_types", node.name, f"'{target}' has different types: {first} and {kind}.",
                         "Convert one side in a calculated column.")  # fmt: skip
                if column in shape.repeated:
                    repeated.add(target)
        return Shape(columns, None if node.all else frozenset(columns), repeated)

    shape = out.shapes[node.input]
    if isinstance(node, m.FilterNode):
        expression(node.name, node.expression, "filter", shape, node.name)
        fixed = fixed_columns(node.expression)
        keys_left = shape.keys - fixed if shape.keys else None
        return Shape(dict(shape.columns), keys_left if keys_left else shape.keys, set(shape.repeated))

    if isinstance(node, m.ProjectionNode):
        names: dict[str, str] = {}
        for c in node.columns:
            if c.column not in shape.columns:
                fail("graphical.unknown_column", node.name, f"Column '{c.column}' does not exist in the input.",
                     "Use an existing column. Names are case-sensitive.")  # fmt: skip
                continue
            target = c.rename_to or c.column
            if target in names.values():
                fail("graphical.duplicate_column", node.name, f"Two columns are named '{target}'.", "Rename one.")
            names[c.column] = target
        keys = frozenset(names[k] for k in shape.keys) if shape.keys and shape.keys <= names.keys() else None
        return Shape({t: shape.columns[c] for c, t in names.items()}, keys, {names[c] for c in shape.repeated if c in names})

    if isinstance(node, m.CalculatedNode):
        result = Shape(dict(shape.columns), shape.keys, set(shape.repeated))
        for calc in node.columns:
            refs = expression(node.name, calc.expression, "calculated", shape, calc.name)
            if calc.name in shape.columns and calc.name in (shape.keys or ()):
                result.keys = None
            result.columns[calc.name] = calc.type
            result.repeated.discard(calc.name)
            if refs and all(r in shape.repeated for r in refs):
                result.repeated.add(calc.name)
        return result

    assert isinstance(node, m.AggregationNode)
    result = Shape()
    for c_name in node.group_by:
        if c_name not in shape.columns:
            fail("graphical.unknown_column", node.name, f"Column '{c_name}' does not exist in the input.", "Use an existing column.")
            continue
        result.columns[c_name] = shape.columns[c_name]
    for a in node.aggregations:
        function = a.function.upper()
        if function not in {"SUM", "COUNT", "MIN", "MAX"}:
            action = "Aggregate SUM and COUNT and divide them in a calculated column of a stacked view, or use the analytic model."
            fail("graphical.aggregation", node.name, f"{function} is not available. Datasphere offers SUM, COUNT, MIN and MAX.",
                 action if function == "AVG" else "Use one of the four functions, or save a question.")  # fmt: skip
        if a.column not in shape.columns:
            fail("graphical.unknown_column", node.name, f"Column '{a.column}' does not exist in the input.", "Use an existing column.")
            continue
        if a.column in node.group_by:
            fail("graphical.aggregation", node.name, f"'{a.column}' is both grouped and aggregated.",
                 "Copy it in a calculated column first if you need both.")  # fmt: skip
        kind = shape.columns[a.column]
        if family(kind) not in {"number", None}:
            fail("graphical.aggregation", node.name, f"'{a.column}' is {kind}. Aggregated columns must be numeric.",
                 "Aggregate a numeric column.")  # fmt: skip
        if function == "SUM" and a.column in shape.repeated:
            fail("grain.repeated_measure", f"{node.name}.{a.column}",
                 "A join before this step repeats the value on several rows, so the total would be too high.",
                 "Aggregate before the join, in a stacked view.")  # fmt: skip
        if function == "COUNT":
            fail("graphical.count_distinct", node.name, "SAP documents COUNT as the number of distinct values, not of rows.",
                 "Confirm this is what the FSD asks for and add a test for it.", True)  # fmt: skip
        result.columns[a.column] = "BIGINT" if function == "COUNT" else kind
    if node.having:
        expression(node.name, node.having, "having", shape, node.name)
    result.keys = frozenset(node.group_by) or None
    return result


def _join(node: m.JoinNode, out: Analysis, obj: m.DesignObjectIn, allowed: set[str], fail: object) -> Shape:
    assert callable(fail)
    left, right = out.shapes[node.left], out.shapes[node.right]
    for pair in node.on:
        for side, shape, column in (("left", left, pair.left), ("right", right, pair.right)):
            if column not in shape.columns:
                fail("graphical.unknown_column", node.name, f"Join column '{column}' does not exist on the {side} side.",
                     "Use an existing column. Names are case-sensitive.")  # fmt: skip
        a, b = family(left.columns.get(pair.left)), family(right.columns.get(pair.right))
        if a and b and a != b:
            fail("graphical.join_types", node.name, f"{pair.left} and {pair.right} have different types.",
                 "Convert one side in a calculated column before the join.", True)  # fmt: skip
    if node.join_type == "cross":
        if f"cross_join:{obj.name}.{node.name}" not in allowed:
            fail("graphical.cross_join", node.name, "A cross join needs an approved decision.",
                 f"Save a decision that allows 'cross_join:{obj.name}.{node.name}', or use another join.")  # fmt: skip
    elif not node.on:
        fail("graphical.join_condition", node.name, "The join has no column mapping.", "Add the join columns.")

    left_unique = bool(left.keys) and left.keys <= {p.left for p in node.on}  # type: ignore[operator]
    right_unique = bool(right.keys) and right.keys <= {p.right for p in node.on}  # type: ignore[operator]
    say_left, say_right = node.cardinality.split(" TO ")
    for side, says, unique, shape in (("left", say_left, left_unique, left), ("right", say_right, right_unique, right)):
        if says != "MANY" and not unique and shape.columns:
            why = f"its keys are {sorted(shape.keys)}, which the join does not cover" if shape.keys else "its keys are not known"
            fail("grain.cardinality", node.name,
                 f"The cardinality {node.cardinality} says one row on the {side} side, but {why}.",
                 "Correct the cardinality or the join columns, or record the keys of the source.")  # fmt: skip
        if says == "MANY" and unique:
            fail("grain.cardinality_loose", node.name, f"The {side} side is unique on the join columns, but MANY is declared.",
                 "Declare ONE on that side.", True)  # fmt: skip
        if says == "EXACT ONE":
            fail("grain.exact_one", node.name, "EXACT ONE promises that a match always exists. Wrong results are possible if it does not.",
                 "Add a test that counts rows without a match.", True)  # fmt: skip

    columns = dict(left.columns)
    dropped = []
    joined = {(p.left, p.right) for p in node.on}
    for name, kind in right.columns.items():
        if name in columns:
            dropped.append(name)
            if (name, name) not in joined:
                fail("graphical.duplicate_column", node.name, f"Both sides have a column '{name}' with possibly different content. "
                     "The left one is kept.", "Rename one side in a projection before the join if you need both.", True)  # fmt: skip
        else:
            columns[name] = kind
    if dropped:
        out.dropped[node.name] = dropped

    repeated = set(left.repeated) | (set(right.repeated) - set(dropped))
    if not right_unique:
        repeated |= set(left.columns)
    if not left_unique:
        repeated |= set(right.columns) - set(dropped)
    if not left_unique and not right_unique:
        fail("grain.many_to_many", node.name, "Neither side is unique on the join columns, so rows multiply.",
             "Aggregate one side first, or complete the join columns.")  # fmt: skip
    # A right-side key that was dropped has the same value in its left partner.
    partner = {p.right: p.left for p in node.on}
    right_keys = frozenset(partner.get(k, k) if k in dropped or k in partner else k for k in right.keys) if right.keys else None
    if right_unique and node.join_type in {"inner", "left"}:
        keys = left.keys
    elif left_unique and node.join_type in {"inner", "right"}:
        keys = right_keys
    elif left.keys and right_keys:
        keys = left.keys | right_keys
    else:
        keys = None
    return Shape(columns, keys, repeated)


def family(kind: str | None) -> str | None:
    """Group data types so that Decimal(15,2) and Double compare as numbers."""
    if not kind:
        return None
    k = kind.lower().split("(")[0].replace("cds.", "").replace("hana.", "").strip()
    if k in {"decimal", "double", "integer", "int", "int16", "int32", "integer64", "int64", "bigint", "smallint", "tinyint",
             "real", "float", "smalldecimal", "number", "numeric", "amount", "quantity", "decimalfloat"}:  # fmt: skip
        return "number"
    if k in {"string", "largestring", "nvarchar", "varchar", "char", "nchar", "text", "uuid"}:
        return "text"
    if k in {"date", "datetime", "timestamp", "seconddate"}:
        return "date"
    if k == "time":
        return "time"
    if k == "boolean":
        return "boolean"
    return None
