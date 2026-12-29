"""Simplicity: warnings about objects and logic that could be left out."""

from __future__ import annotations

from .. import models as m
from ..models import Finding
from ..state import State


def check(state: State) -> list[Finding]:
    out: list[Finding] = []

    def warn(rule: str, item: str, reason: str, action: str) -> None:
        out.append(Finding(rule=rule, severity="warning", item=item, reason=reason, next_action=action))

    logic: dict[str, str] = {}
    readers: dict[str, list[str]] = {}
    for name, obj in state.designs.items():
        for node in obj.nodes:
            if isinstance(node, m.SourceNode):
                readers.setdefault(node.object, []).append(name)
    for name, obj in state.designs.items():
        kinds = [n.type for n in obj.nodes]
        if obj.type == "graphical_view" and set(kinds) <= {"source", "projection"} and kinds.count("source") == 1:
            adds = obj.associations or obj.data_access_control or obj.semantic_usage != "relational_dataset"
            if not adds:
                warn("simplicity.pass_through", name, "The view only passes columns through.", "Read the source directly.")
        if obj.type == "graphical_view" and len(set(readers.get(name, []))) == 1:
            reader = state.designs[readers[name][0]]
            needed = {"aggregation", "union"} & set(kinds) or obj.persisted or obj.data_access_control
            if reader.type == "graphical_view" and not needed:
                warn("simplicity.extra_layer", name, f"Only {reader.name} reads this view, and it has no aggregation or union.",
                     f"Consider moving its nodes into {reader.name}.")  # fmt: skip
        for node in obj.nodes:
            texts = []
            if isinstance(node, m.CalculatedNode):
                texts = [(c.name, c.expression) for c in node.columns]
            elif isinstance(node, m.FilterNode):
                texts = [(node.name, node.expression)]
            for label, text in texts:
                key = "".join(text.lower().split())
                where = f"{name}.{label}"
                if key in logic and not logic[key].startswith(f"{name}."):
                    warn("simplicity.duplicate_logic", where, f"The same logic exists in {logic[key]}.", "Keep it in one shared view.")
                logic.setdefault(key, where)
        _unused_joins(state, name, obj, warn)
    return out


def _unused_joins(state: State, name: str, obj: m.DesignObject, warn: object) -> None:
    assert callable(warn)
    if obj.type != "graphical_view" or len([n for n in obj.nodes if n.type == "source"]) < 2:
        return
    used: set[str] = {c.name for c in obj.columns}
    text = " ".join(
        n.model_dump_json() for n in obj.nodes if n.type in {"filter", "projection", "calculated", "aggregation", "union"}
    )
    analysis = state.analyses[name]
    for node in obj.nodes:
        if isinstance(node, m.JoinNode) and node.join_type == "left" and node.right in analysis.sources:
            columns = [c.name for c in analysis.sources[node.right].columns if c.name not in analysis.dropped.get(node.name, [])]
            if columns and not any(c in used or c in text for c in columns):
                warn("simplicity.unused_join", f"{name}.{node.name}",
                     f"Nothing from {analysis.sources[node.right].name} is used after this left join.", "Remove the join.")  # fmt: skip
