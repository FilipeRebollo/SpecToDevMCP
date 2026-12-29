"""A read-only snapshot of the project, with the derived facts that validators and the workflow share."""

from __future__ import annotations

from functools import cached_property

from . import models as m
from . import rules as rules_module
from .analysis import Analysis, SourceInfo, analyze_object
from .signing import signature_is_valid
from .store import DriverError, Store, digest


def same_name(a: str | None, b: str | None) -> bool:
    def clean(value: str | None) -> str:
        return "".join(ch for ch in (value or "").lower() if ch.isalnum())

    return bool(clean(a)) and clean(a) == clean(b)


class State:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.documents = store.all(m.Document)
        self.sections = sorted(store.all(m.Section), key=lambda s: (s.document_id != "FSD", s.document_id, s.order))
        self.items = sorted(store.all(m.Item), key=lambda i: (i.document_id, i.order))
        self.requirements = {r.id: r for r in store.all(m.Requirement)}
        self.questions = {q.id: q for q in store.all(m.Question)}
        self.decisions = {d.id: d for d in store.all(m.Decision)}
        self.discoveries = {d.id: d for d in store.all(m.Discovery)}
        self.builds = {b.object: b for b in store.all(m.Build)}
        self.tests = {t.id: t for t in store.all(m.Test)}
        self.approvals = {a.id: a for a in store.all(m.Approval)}
        self.requests = {r.id: r for r in store.all(m.ApprovalRequest)}
        designs = {d.name: d for d in store.all(m.DesignObject)}
        self.designs = _in_build_order(designs)
        self.signed_subjects = set(filter(None, store.setting("require_signed").split(",")))

    # --- FSD ---

    @cached_property
    def fsd_items(self) -> dict[str, m.Item]:
        return {i.id: i for i in self.items if i.document_id == "FSD" and not i.removed}

    @cached_property
    def covered_items(self) -> set[str]:
        return {r.item_id for r in self.requirements.values() if r.item_id}

    def is_dismissed(self, item: m.Item) -> bool:
        return bool(item.dismissed_reason) and item.dismissed_text == item.text

    @cached_property
    def open_items(self) -> list[m.Item]:
        return [i for i in self.fsd_items.values() if i.id not in self.covered_items and not self.is_dismissed(i)]

    @cached_property
    def waiting_items(self) -> set[str]:
        """Open items that an unanswered question names. They wait, so that the work on other items can go on."""
        named = {i for q in self.questions.values() if q.answer is None for i in q.affects}
        return {i.id for i in self.open_items if i.id in named or i.section_id in named}

    # --- rules ---

    @cached_property
    def rules_error(self) -> str | None:
        try:
            rules_module.load(self.store)
        except DriverError as error:
            return str(error)
        return None

    @cached_property
    def rules(self) -> rules_module.Rules | None:
        return None if self.rules_error else rules_module.load(self.store)

    # --- content hashes: approvals and links stay valid only while these do not change ---

    def ref_hash(self, ref: str) -> str:
        """Hash of what an ID points to; empty when it does not exist."""
        if ref in self.fsd_items:
            return digest(self.fsd_items[ref].text)
        entity = self.requirements.get(ref) or self.decisions.get(ref)
        return digest(entity) if entity else ""

    def subject_hash(self, subject: str, target: str) -> str:
        if subject == "requirements":
            items = [(i.id, i.text, i.dismissed_reason if self.is_dismissed(i) else None) for i in self.fsd_items.values()]
            return digest([items, [self.ref_hash(r) for r in self.requirements]])
        if subject == "rules":
            return rules_module.content_hash(self.rules) if self.rules else ""
        if subject == "design":
            reused = [
                (o.space, o.name, [c.model_dump() for c in o.columns])
                for d in self.discoveries.values() for o in d.objects if o.verdict == "reuse"
            ]  # fmt: skip
            designs = [d.model_dump(mode="json") for d in self.designs.values()]
            return digest([designs, reused, self.subject_hash("rules", "")])
        if subject == "waiver":
            request = self.requests.get(f"waiver:{target}")
            return digest([self.ref_hash(target), request.reason if request else ""])
        if subject == "decision":
            return self.ref_hash(target)
        raise DriverError(f"Unknown approval subject '{subject}'.")

    def approval(self, subject: str, target: str = "") -> m.Approval | None:
        """The approval, only if it is still valid for the current content."""
        found = self.approvals.get(f"{subject}:{target}")
        if not found or found.content_hash != self.subject_hash(subject, target):
            return None
        if found.channel == "signed":
            return found if signature_is_valid(self.store, found) else None
        return None if subject in self.signed_subjects else found

    def decision_approved(self, decision_id: str) -> bool:
        return decision_id in self.decisions and self.approval("decision", decision_id) is not None

    @cached_property
    def allowed(self) -> set[str]:
        return {a for d in self.decisions.values() if self.decision_approved(d.id) for a in d.allows}

    def waived(self, requirement_id: str) -> bool:
        return self.approval("waiver", requirement_id) is not None

    # --- objects ---

    @cached_property
    def reused(self) -> dict[str, tuple[m.DiscoveredObjectIn, m.Discovery]]:
        """Existing objects chosen for reuse; the latest evidence wins."""
        return {o.name: (o, d) for d in self.discoveries.values() for o in d.objects if o.verdict == "reuse"}

    def sources_for(self, name: str | None = None) -> dict[str, SourceInfo]:
        out = {
            o.name: SourceInfo(o.name, o.space, "existing", o.columns, d.status == "captured")
            for o, d in self.reused.values()
        }
        for d in self.designs.values():
            if d.name != name:
                out[d.name] = SourceInfo(
                    d.name, d.space, "new", [m.ObjectColumn(name=c.name, type=c.type, key=c.name in d.keys) for c in d.columns],
                    True, d.semantic_usage, d.layer,
                )  # fmt: skip
        return out

    @cached_property
    def analyses(self) -> dict[str, Analysis]:
        return {n: analyze_object(d, self.sources_for(n), self.allowed) for n, d in self.designs.items()}

    @cached_property
    def final_objects(self) -> list[m.DesignObject]:
        """Objects no other design object reads from. The fields of the FSD must reach these.

        A dimension linked by an association counts as final: its fields are available through the link.
        """
        consumed = {n.object for d in self.designs.values() for n in d.nodes if isinstance(n, m.SourceNode)}
        return [d for d in self.designs.values() if d.name not in consumed]


def _in_build_order(designs: dict[str, m.DesignObject]) -> dict[str, m.DesignObject]:
    out: dict[str, m.DesignObject] = {}

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in out or name not in designs or name in path:
            return
        for node in designs[name].nodes:
            if isinstance(node, m.SourceNode):
                visit(node.object, (*path, name))
        out[name] = designs[name]

    for name in sorted(designs):
        visit(name, ())
    return out
