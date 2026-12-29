"""Naming and architecture rules: an editable YAML file drafted from the customer's documents."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AfterValidator, Field, ValidationError

from . import models as m
from .documents import normalize
from .store import STATE_DIR, DriverError, Store, digest

RULES_FILE = "rules.yaml"


def _regex(value: str) -> str:
    try:
        re.compile(value)
    except re.error as error:
        raise ValueError(f"not a valid regular expression: {error}") from error
    return value


Pattern = Annotated[str, Field(max_length=300), AfterValidator(_regex)]


class RuleSource(m.Strict):
    item: str = Field(description="Guideline item, such as G1-S02.03.")
    quote: str = Field(min_length=3, max_length=500)


class Layer(m.Strict):
    id: str
    description: str = ""
    spaces: list[str] = []
    reads_from: list[str] | None = None  # layer IDs, or 'source' for existing objects
    source: RuleSource


class ObjectNameRule(m.Strict):
    id: str
    pattern: Pattern
    type: Literal["graphical_view", "analytic_model"] | None = None
    layer: str | None = None
    semantic_usage: str | None = None
    example: str = ""
    source: RuleSource


class ColumnNameRule(m.Strict):
    id: str
    pattern: Pattern
    role: Literal["key", "attribute", "measure", "technical"] | None = None
    example: str = ""
    source: RuleSource


class NotCheckable(m.Strict):
    guideline: str
    source: RuleSource


class Rules(m.Strict):
    sample: bool = False
    layers: list[Layer] = Field(min_length=1)
    object_names: list[ObjectNameRule] = []
    column_names: list[ColumnNameRule] = []
    not_checkable: list[NotCheckable] = []

    def sources(self) -> list[RuleSource]:
        groups = (self.layers, self.object_names, self.column_names, self.not_checkable)
        return [r.source for group in groups for r in group]


def rules_path(project: Path) -> Path:
    return project / STATE_DIR / RULES_FILE


def load(store: Store) -> Rules | None:
    path = rules_path(store.project)
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return Rules.model_validate(data)
    except yaml.YAMLError as error:
        raise DriverError(f"{RULES_FILE} is not valid YAML: {str(error)[:300]}") from error
    except ValidationError as error:
        lines = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:8]]
        raise DriverError(f"{RULES_FILE} has errors. " + "; ".join(lines)) from error


def content_hash(rules: Rules) -> str:
    return digest(rules)


def check_file(store: Store, rules: Rules) -> list[m.Finding]:
    """Every rule must quote a registered guideline, and every guideline must be used or listed as not checkable."""
    out = []
    items = {i.id: i for i in store.all(m.Item) if i.document_id != "FSD" and not i.removed}
    for source in rules.sources():
        item = items.get(source.item)
        if not item:
            reason = f"Guideline item '{source.item}' does not exist."
        elif normalize(source.quote).lower() not in item.text.lower():
            reason = f"The quote does not appear in guideline item {source.item}."
        else:
            continue
        out.append(m.Finding(rule="rules.source", item=source.item, reason=reason,
                             next_action="Quote the customer's guideline word for word. Never invent a rule."))  # fmt: skip
    layer_ids = {layer.id for layer in rules.layers}
    for layer in rules.layers:
        for name in set(layer.reads_from or []) - layer_ids - {"source"}:
            out.append(m.Finding(rule="rules.layer", item=layer.id, reason=f"Unknown layer '{name}'.",
                                 next_action="Use a layer ID from this file, or 'source'."))  # fmt: skip
    used = {s.item for s in rules.sources()}
    unused = [i for i in items if i not in used and not items[i].dismissed_reason]
    if unused:
        out.append(m.Finding(rule="rules.unused_guideline", severity="warning", item=", ".join(unused[:15]),
                             reason=f"{len(unused)} guideline item(s) are neither a rule nor listed under not_checkable.",
                             next_action="Add them to rules.yaml. Use not_checkable when code cannot check them."))  # fmt: skip
    return out
