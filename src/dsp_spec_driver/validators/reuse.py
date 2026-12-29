"""Reuse: no new object without a recorded search and reasons for what was rejected."""

from __future__ import annotations

from .. import models as m
from ..models import Finding
from ..state import State


def check_object(state: State, obj: m.DesignObjectIn) -> list[Finding]:
    unknown = [i for i in obj.discovery_ids if i not in state.discoveries]
    if not obj.discovery_ids or unknown:
        reason = f"Unknown discovery evidence: {', '.join(unknown)}." if unknown else "A new object needs evidence of a search for a reusable one."
        return [Finding(rule="reuse.no_evidence", item=obj.name, reason=reason,
                        next_action="Search with the Datasphere tools, call record_discovery, and list its ID in discovery_ids.")]  # fmt: skip
    return []


def check_discovery(state: State) -> list[Finding]:
    out = []
    searched = {r for d in state.discoveries.values() for r in d.requirement_ids}
    for r in state.requirements.values():
        if r.type == "source" and r.id not in searched:
            out.append(Finding(rule="reuse.not_searched", item=r.id, reason=f"No search is recorded for source '{r.entity}'.",
                               next_action="Search for it with the Datasphere tools and call record_discovery."))  # fmt: skip
    return out


def check(state: State) -> list[Finding]:
    out = [f for obj in state.designs.values() for f in check_object(state, obj)]
    for d in state.discoveries.values():
        for o in d.objects:
            if o.verdict == "rejected" and not o.reason.strip():
                out.append(Finding(rule="reuse.no_reason", item=f"{d.id}.{o.name}", reason="A rejected candidate has no reason.",
                                   next_action="Record the discovery again with a reason."))  # fmt: skip
    out += [f for a in state.analyses.values() for f in a.findings if f.rule.startswith("reuse.")]
    claimed = sorted({s.name for a in state.analyses.values() for s in a.sources.values() if not s.captured})
    if claimed:
        out.append(Finding(rule="reuse.claimed", severity="warning", item=", ".join(claimed),
                           reason="Only the agent reported these objects. No hook saw the Datasphere call.",
                           next_action="Check that they exist before approving, or repeat the call with hooks active."))  # fmt: skip
    return out
