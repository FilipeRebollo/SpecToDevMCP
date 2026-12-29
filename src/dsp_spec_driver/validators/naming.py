"""Naming and architecture rules from the approved rules.yaml, plus SAP's own limits on technical names."""

from __future__ import annotations

import re

from .. import models as m
from ..models import Finding
from ..rules import check_file
from ..state import State


def check(state: State) -> list[Finding]:
    if state.rules_error:
        return [Finding(rule="rules.invalid", item="rules.yaml", reason=state.rules_error, next_action="Correct the file.")]
    rules = state.rules
    if rules is None:
        return [Finding(rule="rules.missing", item="rules.yaml", reason="There is no .dsp-spec/rules.yaml.",
                        next_action="Draft it from the registered guidelines, then request approval."),]  # fmt: skip
    out = check_file(state.store, rules)
    if not state.approval("rules"):
        out.append(Finding(rule="rules.not_approved", item="rules.yaml", reason="The rules are new or changed and not approved.",
                           next_action="Show the file to the user, then call request_approval with subject 'rules'."))  # fmt: skip
    layers = {layer.id: layer for layer in rules.layers}

    def fail(rule: str, item: str, reason: str, action: str, warning: bool = False) -> None:
        out.append(Finding(rule=rule, severity="warning" if warning else "error", item=item, reason=reason, next_action=action))

    for name, obj in state.designs.items():
        for label in [name, *(f"{c.name}" for c in obj.columns)]:
            if not re.fullmatch(r"[A-Za-z0-9_]+", label):
                fail("naming.sap", f"{name}.{label}", "SAP allows only letters, digits and underscores in technical names.", "Rename it.")
        layer = layers.get(obj.layer)
        if not layer:
            fail("architecture.layer", name, f"Layer '{obj.layer}' is not in the rules.", f"Use one of: {', '.join(layers)}.")
        else:
            if layer.spaces and obj.space not in layer.spaces:
                fail("architecture.space", name, f"Layer '{layer.id}' belongs in space {', '.join(layer.spaces)}, not '{obj.space}'.",
                     "Correct the space or the layer.")  # fmt: skip
            if layer.reads_from is not None:
                for info in state.analyses[name].sources.values():
                    origin = info.layer if info.kind == "new" else "source"
                    if origin not in layer.reads_from:
                        fail("architecture.reads_from", name, f"Layer '{layer.id}' may not read from {info.name} ({origin}).",
                             f"Read from: {', '.join(layer.reads_from) or 'nothing'}.")  # fmt: skip
        applied = [
            r for r in rules.object_names
            if r.type in (None, obj.type) and r.layer in (None, obj.layer) and r.semantic_usage in (None, obj.semantic_usage)
        ]  # fmt: skip
        for r in applied:
            if not re.fullmatch(r.pattern, name):
                example = f" Example: {r.example}." if r.example else ""
                fail(f"naming.{r.id}", name, f"The name does not match {r.pattern}.", f"Rename the object.{example}")
        if rules.object_names and not applied:
            fail("naming.no_rule", name, "No naming rule covers this kind of object.", "Check the name with the user.", True)
        for c in obj.columns:
            for cr in rules.column_names:
                if cr.role in (None, c.role) and not re.fullmatch(cr.pattern, c.name) and not _inherited(state, name, c):
                    example = f" Example: {cr.example}." if cr.example else ""
                    fail(f"naming.{cr.id}", f"{name}.{c.name}", f"The name does not match {cr.pattern}.", f"Rename the column.{example}")
    return out


def _inherited(state: State, name: str, column: m.OutputColumn) -> bool:
    """Hidden technical columns may keep the name they have in the source."""
    if column.role != "technical":
        return False
    return any(column.name == c.name for s in state.analyses[name].sources.values() for c in s.columns)
