"""Graphical view compatibility. The checks run in analysis.py while following the nodes."""

from __future__ import annotations

from ..models import Finding
from ..state import State


def check(state: State) -> list[Finding]:
    out = [f for a in state.analyses.values() for f in a.findings if f.rule.startswith("graphical.")]
    for name, obj in state.designs.items():
        produced = state.analyses[name].output.columns
        names = [c.name for c in obj.columns]
        for c in obj.columns:
            if c.name not in produced:
                out.append(Finding(rule="graphical.missing_output", item=f"{name}.{c.name}", reason="The last node does not return this column.",
                                   next_action="Add it to the nodes, or remove it from the output."))  # fmt: skip
            elif not c.type:
                out.append(Finding(rule="graphical.unknown_type", item=f"{name}.{c.name}", reason="The data type is not known from the sources.",
                                   next_action="Send the type of this column."))  # fmt: skip
        for repeated in {n for n in names if names.count(n) > 1}:
            out.append(Finding(rule="graphical.duplicate_column", item=f"{name}.{repeated}", reason="The output lists this column twice.",
                               next_action="Remove one."))  # fmt: skip
    return out
