"""Make Datasphere responses small before they reach the model, and keep the full definition for later.

Three rules protect quality:
- Definitions are stored in full, and the agent can always read the original.
- Tables are rewritten without losing values. Left-out rows are always announced.
- Anything that is not understood is passed on unchanged.
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import models as m

MAX_FULL = 500_000  # characters kept of one definition
MANY_COLUMNS = 150
NAME_KEYS = ("technicalName", "technical_name", "name", "objectName", "object_name", "assetName", "asset_name", "id")
SPACE_KEYS = ("space", "spaceName", "space_name", "space_id", "spaceId", "schema", "schemaName")
COLUMN_KEYS = ("columns", "elements", "fields", "attributes", "properties")
TYPE_KEYS = ("type", "dataType", "data_type", "edmType")
KEY_KEYS = ("key", "isKey", "is_key", "primaryKey", "primary_key")
LABEL_KEYS = ("@EndUserText.label", "label", "businessName", "business_name", "title", "description")
DATA_KEYS = ("rows", "data", "records", "value", "results", "sample", "preview")


def unwrap(result: Any) -> Any:
    """The response itself, without the envelopes that MCP and the editors put around it."""
    if isinstance(result, str):
        text = result.strip()
        if text[:1] in ("{", "["):
            try:
                return unwrap(json.loads(text))
            except ValueError:
                return result
        return result
    if isinstance(result, dict):
        for key in ("textResultForLlm", "text_result_for_llm"):
            if key in result:
                return unwrap(result[key])
        if isinstance(result.get("content"), list) and all(isinstance(b, dict) and "type" in b for b in result["content"]):
            return unwrap(result["content"])
    if isinstance(result, list) and result and all(isinstance(b, dict) and b.get("type") == "text" and "text" in b for b in result):
        parts = [unwrap(b["text"]) for b in result]
        return parts[0] if len(parts) == 1 else parts
    return result


def is_error(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    kind = result.get("resultType") or result.get("result_type")
    return bool(result.get("isError") or result.get("is_error") or (kind and kind != "success"))


def _first(value: dict[str, Any], keys: tuple[str, ...]) -> Any:
    return next((value[k] for k in keys if value.get(k) not in (None, "")), None)


def _type(column: dict[str, Any]) -> str | None:
    kind = _first(column, TYPE_KEYS)
    if not isinstance(kind, str):
        return None
    kind = kind.removeprefix("cds.").removeprefix("hana.").removeprefix("Edm.")
    if "(" not in kind:
        if column.get("precision") is not None:
            kind += f"({column['precision']},{column.get('scale') or 0})"
        elif column.get("length") is not None:
            kind += f"({column['length']})"
    return kind[:60]


def _columns(value: Any) -> list[m.CapturedColumn]:
    if isinstance(value, dict):
        value = [{"name": k, **v} for k, v in value.items() if isinstance(v, dict)]
    if not isinstance(value, list):
        return []
    out = []
    for c in value:
        name = _first(c, ("technicalName", "technical_name", "columnName", "column_name", "name", "id")) if isinstance(c, dict) else None
        if not isinstance(name, str) or not 0 < len(name) <= 128:
            return []  # not a list of columns
        if c.get("type") in ("cds.Association", "cds.Composition"):
            continue
        label = _first(c, LABEL_KEYS)
        key = any(c.get(k) in (True, "true", "TRUE", 1, "X") for k in KEY_KEYS)
        out.append(m.CapturedColumn(name=name, type=_type(c), key=key, label=str(label)[:80] if label and label != name else ""))
    return out if any(c.type or c.key for c in out) else []


def _query_facts(query: Any) -> tuple[list[str], list[str], list[str]]:
    """Sources, join types and notable steps in the query part of a CSN definition."""
    sources: list[str] = []
    joins: list[str] = []
    steps: set[str] = set()

    def source(node: Any) -> None:
        if isinstance(node, list):
            for n in node:
                source(n)
        elif isinstance(node, dict):
            if isinstance(node.get("ref"), list) and node["ref"]:
                first = node["ref"][0]
                sources.append(str(first.get("id") if isinstance(first, dict) else first))
            if isinstance(node.get("join"), str):
                joins.append(node["join"].lower())
            for k in ("args", "from"):
                if k in node:
                    source(node[k])
            walk(node)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "SELECT" and isinstance(v, dict):
                    source(v.get("from"))
                    steps.update(s for f, s in (("where", "filter"), ("groupBy", "aggregation"), ("having", "having")) if v.get(f))
                    if any(isinstance(c, dict) and ("xpr" in c or "func" in c) for c in v.get("columns") or []):
                        steps.add("calculated columns")
                elif k == "SET" and isinstance(v, dict):
                    steps.add("union")
                    for a in v.get("args") or []:
                        walk(a)

    walk(query)
    return list(dict.fromkeys(s.rsplit(".", 1)[-1] for s in sources)), joins, sorted(steps)


def find_definitions(value: Any, arguments: Any) -> list[m.Capture]:
    """Object definitions in a response. Responses with data rows never count as definitions."""
    asked = arguments if isinstance(arguments, dict) else {}
    out: list[m.Capture] = []

    def add(name: Any, body: dict[str, Any], columns: list[m.CapturedColumn]) -> None:
        if not isinstance(name, str) or not name:
            return
        space = _first(body, SPACE_KEYS) or _first(asked, SPACE_KEYS)
        short = name.rsplit(".", 1)[-1]
        sources, joins, steps = _query_facts(body.get("query"))
        kind = body.get("objectType") or body.get("object_type") or body.get("assetType") or ("view" if body.get("query") else None)
        if not kind:
            kind = body["type"] if isinstance(body.get("type"), str) else "table" if body.get("kind") == "entity" else "object"
        out.append(m.Capture(
            name=short, space=str(space or ""), type=str(kind)[:60], columns=columns, sources=sources, joins=joins, steps=steps,
            full=json.dumps(body, ensure_ascii=False, separators=(",", ":"))[:MAX_FULL],
        ))  # fmt: skip

    def visit(node: Any, name: Any, depth: int) -> None:
        if depth > 4 or not isinstance(node, dict):
            return
        if any(isinstance(node.get(k), list) and node[k] for k in DATA_KEYS):
            inner = node.get("data")
            if isinstance(inner, list) or not isinstance(inner, dict):
                return
        if isinstance(node.get("definitions"), dict):
            for n, body in node["definitions"].items():
                visit(body, n, depth + 1)
            return
        for key in COLUMN_KEYS:
            if columns := _columns(node.get(key)):
                asked_name = _first(asked, NAME_KEYS) or next((v for k, v in asked.items() if isinstance(v, str) and re.search(r"(?i)object|asset|view|table", k)), None)
                add(name or _first(node, NAME_KEYS) or asked_name, node, columns)
                return
        for key in ("data", "result", "definition", "object", "asset", "metadata"):
            if isinstance(node.get(key), dict):
                visit(node[key], name or _first(node, NAME_KEYS), depth + 1)

    visit(value, None, 0)
    return out


def describe(c: m.Capture, words: set[str] | None = None) -> str:
    """One line per column. For very wide objects, columns that fit the FSD come with details, the others by name."""
    facts = [c.name, c.space or "space unknown", c.type, f"{len(c.columns)} columns", "* = key"]
    lines = [" | ".join(facts)]
    if c.sources:
        lines.append(f"Reads from: {', '.join(c.sources)}")
    if c.joins or c.steps:
        lines.append("Logic: " + ", ".join([f"{j} join" for j in c.joins] + c.steps))

    def line(x: m.CapturedColumn) -> str:
        return f"{x.name}{'*' if x.key else ''} {x.type or '?'} {x.label}".rstrip()

    if len(c.columns) <= MANY_COLUMNS or words is None:
        return "\n".join([*lines, *map(line, c.columns)])
    detailed = [x for x in c.columns if x.key or words & _words(f"{x.name} {x.label}")]
    chosen = {x.name for x in detailed}
    others = [x.name for x in c.columns if x.name not in chosen]
    return "\n".join([*lines, *map(line, detailed), f"Other columns, by name only: {', '.join(others)}"])


def _words(text: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Za-zÀ-ÿ]{4,}", text)}


def fsd_words(requirements: list[m.Requirement]) -> set[str]:
    return set().union(*(_words(f"{r.field_name or ''} {r.statement} {r.quote or ''}") for r in requirements)) if requirements else set()


# --- other responses ---


def _cell(value: Any) -> str:
    if value is None:
        return "null"
    if value == "":
        return "''"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\n", "\\n")


def _table(names: list[str], rows: list[list[Any]], limit: int) -> str:
    empty = [i for i in range(len(names)) if len(rows) > 1 and all(r[i] is None for r in rows)]
    keep = [i for i in range(len(names)) if i not in empty]
    lines = ["|".join(names[i] for i in keep)] + ["|".join(_cell(r[i]) for i in keep) for r in rows[:limit]]
    if empty:
        lines.append(f"[always null: {', '.join(names[i] for i in empty)}]")
    if len(rows) > limit:
        lines.append(f"[{len(rows) - limit} of {len(rows)} rows left out. Aggregate, filter or select fewer rows if you need them.]")
    return "\n".join(lines)


def squeeze(value: Any, limit: int) -> Any:
    """Write lists of similar records as tables, so that field names appear once."""
    if isinstance(value, dict):
        names, rows = value.get("columns"), value.get("rows")
        if (
            isinstance(names, list) and isinstance(rows, list) and rows and all(isinstance(n, str) for n in names)
            and all(isinstance(r, list) and len(r) == len(names) for r in rows)
        ):  # fmt: skip
            rest = {k: squeeze(v, limit) for k, v in value.items() if k not in ("columns", "rows")}
            return {**rest, "table": _table(names, rows, limit)}
        return {k: squeeze(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) >= 3 and all(isinstance(r, dict) and r and not any(isinstance(v, dict | list) for v in r.values()) for r in value):
            names = list(dict.fromkeys(k for r in value for k in r))
            if sum(len(r) for r in value) >= 0.7 * len(names) * len(value) and all(set(names) == set(r) for r in value):
                return _table(names, [[r[n] for n in names] for r in value], limit)
        return [squeeze(v, limit) for v in value]
    return value


def compact(value: Any, limit: int) -> str:
    result = squeeze(value, limit)
    if isinstance(result, dict) and set(result) == {"table"}:
        result = result["table"]
    if isinstance(result, str):
        return result
    # Tables read better, and cost less, outside of the JSON escaping.
    tables: list[str] = []

    def lift(node: Any) -> Any:
        if isinstance(node, str) and "\n" in node and "|" in node:
            tables.append(node)
            return f"(table {len(tables)})"
        if isinstance(node, dict):
            return {k: lift(v) for k, v in node.items()}
        return [lift(v) for v in node] if isinstance(node, list) else node

    text = json.dumps(lift(result), ensure_ascii=False, separators=(",", ":"))
    return "\n".join([text, *(f"table {n}:\n{t}" for n, t in enumerate(tables, 1))])
