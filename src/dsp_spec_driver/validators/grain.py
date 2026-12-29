"""Grain: keys, cardinality, repeated rows and measures at the wrong level."""

from __future__ import annotations

from .. import models as m
from ..analysis import family
from ..models import Finding
from ..state import State, same_name


def _column_for(state: State, obj: m.DesignObject, field: str) -> str | None:
    """The output column that carries an FSD field, by mapping first and by name second."""
    ids = {r.id for r in state.requirements.values() if r.type == "field" and same_name(r.field_name, field)}
    for c in obj.columns:
        if ids & set(c.mapped_to):
            return c.name
    return next((c.name for c in obj.columns if same_name(c.name, field) or same_name(c.business_name, field)), None)


def check(state: State) -> list[Finding]:
    out: list[Finding] = []

    def fail(rule: str, item: str, reason: str, action: str, warning: bool = False) -> None:
        out.append(Finding(rule=rule, severity="warning" if warning else "error", item=item, reason=reason, next_action=action))

    for name, obj in state.designs.items():
        analysis = state.analyses[name]
        out += [f for f in analysis.findings if f.rule.startswith("grain.")]
        shape = analysis.output
        columns = {c.name: c for c in obj.columns}

        for c in obj.columns:
            kind = shape.columns.get(c.name)
            if family(kind) and family(c.type) and family(kind) != family(c.type):
                fail("grain.type", f"{name}.{c.name}", f"The nodes return {kind}, but the output declares {c.type}.",
                     "Correct the type, or convert it in a calculated column.")  # fmt: skip
            if c.role == "measure" and c.name in shape.repeated:
                fail("grain.repeated_measure", f"{name}.{c.name}", "A join repeats this value on several rows, so totals would be too high.",
                     "Aggregate before the join in a stacked view, or take the measure from the lowest-level source.")  # fmt: skip
            if c.role == "measure" and family(c.type) not in {"number", None}:
                fail("grain.measure_type", f"{name}.{c.name}", f"A measure must be numeric, not {c.type}.", "Correct the role or type.")

        if obj.type == "analytic_model":
            continue  # its grain follows the user's drill-down; the fact below is checked instead
        if not obj.keys:
            fail("grain.no_keys", name, "No keys are declared.", "List the columns that identify one row.")
            continue
        missing = [k for k in obj.keys if k not in columns]
        if missing:
            fail("grain.key_missing", name, f"Key column(s) not in the output: {', '.join(missing)}.",
                 "Add them. If the FSD does not ask for them, use role 'technical' and exposed false.")  # fmt: skip
        for k in obj.keys:
            if k in columns and columns[k].role not in {"key", "technical"}:
                fail("grain.key_role", f"{name}.{k}", "A declared key has another role.", "Set role to 'key' or 'technical'.")
        for c in obj.columns:
            if c.role == "key" and c.name not in obj.keys:
                fail("grain.key_role", f"{name}.{c.name}", "The column has role 'key' but is not a declared key.", "Correct one of them.")
        if shape.columns:
            if shape.keys is None:
                fail("grain.unproven", name, "The keys cannot be derived from the sources and nodes.",
                     "Record the source keys if known, and test for duplicate rows.", True)  # fmt: skip
            elif not shape.keys <= set(obj.keys):
                fail("grain.keys_not_unique", name, f"Rows are identified by {sorted(shape.keys)}, but the declared keys are {sorted(obj.keys)}.",
                     "Aggregate to the declared keys, or correct the grain.")  # fmt: skip

        for ref in obj.grain_mapped_to:
            r = state.requirements.get(ref)
            if not r or r.type != "grain":
                continue
            wanted = {k: _column_for(state, obj, k) for k in r.grain_keys}
            unknown = [k for k, v in wanted.items() if v is None]
            if unknown:
                fail("grain.required_key_missing", name, f"{ref} asks for {unknown} in the grain, but the object has no such column.",
                     "Add the column, or map the grain requirement to the right object.")  # fmt: skip
            elif {v for v in wanted.values() if v} != set(obj.keys):
                fail("grain.wrong_level", name, f"{ref} asks for one row per {r.grain_keys}, but the declared keys are {obj.keys}.",
                     "Aggregate to the required grain, or correct the keys.")  # fmt: skip
    return out
