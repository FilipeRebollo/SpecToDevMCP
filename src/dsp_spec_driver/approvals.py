"""Requests and grants of human approval. No MCP tool can grant one on the agent's word."""

from __future__ import annotations

import getpass

from . import models as m
from .signing import sign
from .state import State
from .store import DriverError, Store, now

GATES = {"requirements", "design", "rules"}
APPROVE_COMMAND = "dsp-spec approve"


def request(store: Store, state: State, subject: m.Subject, target: str, reason: str) -> m.ApprovalRequest:
    if subject in GATES:
        target = ""
        if subject == "rules" and not state.rules:
            raise DriverError(state.rules_error or "There is no .dsp-spec/rules.yaml to approve.")
    elif subject == "decision" and target not in state.decisions:
        raise DriverError(f"Decision '{target}' does not exist.")
    elif subject == "question" and target not in state.questions:
        raise DriverError(f"Question '{target}' does not exist.")
    elif subject == "waiver":
        if target not in state.requirements:
            raise DriverError(f"Requirement '{target}' does not exist.")
        if len(reason.strip()) < 10:
            raise DriverError("A waiver needs a reason that explains why the requirement is not tested.")
    key = f"{subject}:{target}"
    existing = state.requests.get(key)
    if existing and (subject != "waiver" or existing.reason == reason.strip()):
        return existing  # repeating the call must not change anything
    entry = m.ApprovalRequest(id=key, subject=subject, target=target, reason=reason.strip(), requested_at=now())
    store.put(entry)
    store.log("approval_requested", key, entry.reason)
    return entry


def is_done(state: State, entry: m.ApprovalRequest) -> bool:
    if entry.subject == "question":
        question = state.questions.get(entry.target)
        return question is None or question.answer is not None
    if entry.subject in {"decision", "waiver"} and not state.ref_hash(entry.target):
        return True  # the subject was removed
    return state.approval(entry.subject, entry.target) is not None


def pending(state: State) -> list[m.ApprovalRequest]:
    return [r for r in state.requests.values() if not is_done(state, r)]


def summary(state: State, entry: m.ApprovalRequest) -> str:
    """What the user is asked to approve, with the risky points first."""
    from .workflow import gate  # imported late to avoid a cycle

    if entry.subject == "question":
        q = state.questions[entry.target]
        options = "".join(f"\n  {n}. {o}" for n, o in enumerate(q.options, 1))
        return f"Question {q.id}: {q.text}{options}"
    if entry.subject == "decision":
        d = state.decisions[entry.target]
        allows = f"\nAllows: {', '.join(d.allows)}" if d.allows else ""
        return f"Decision {d.id}: {d.choice}\nContext: {d.context}\nReason: {d.reason}\nAffects: {', '.join(d.requirement_ids) or '-'}{allows}"
    if entry.subject == "waiver":
        r = state.requirements[entry.target]
        return f"Skip the test of {r.id} ({r.statement})\nReason: {entry.reason}"
    if entry.subject == "requirements":
        dismissed = [i for i in state.fsd_items.values() if state.is_dismissed(i)]
        listed = "".join(f"\n  {i.id}: {i.dismissed_reason}" for i in dismissed[:15])
        more = f"\n  ... and {len(dismissed) - 15} more" if len(dismissed) > 15 else ""
        return (
            f"Requirements: {len(state.requirements)} from {len(state.fsd_items)} FSD items.\n"
            f"Skipped FSD items: {len(dismissed)}{listed}{more}\nFull list: docs/dsp/requirements.md"
        )
    if entry.subject == "rules":
        rules = state.rules
        assert rules
        sample = " THIS IS A SAMPLE, NOT YOUR CUSTOMER'S RULES." if rules.sample else ""
        return (
            f"Naming and architecture rules: {len(rules.layers)} layers, {len(rules.object_names)} object name rules, "
            f"{len(rules.column_names)} column name rules, {len(rules.not_checkable)} guidelines code cannot check.{sample}\n"
            "File: .dsp-spec/rules.yaml"
        )
    findings = [f for f in gate(state, m.Phase.DESIGN) if f.severity == "warning"]
    listed = "".join(f"\n  {f.item}: {f.reason}" for f in findings[:12])
    more = f"\n  ... and {len(findings) - 12} more, see the design document" if len(findings) > 12 else ""
    objects = "".join(f"\n  {d.name} ({d.type}, {d.layer}): {d.grain}" for d in state.designs.values())
    return f"Solution design: {len(state.designs)} new object(s){objects}\nWarnings: {len(findings)}{listed}{more}\nDocument: docs/dsp/solution_design.md"


def needs_signature(state: State, subject: str) -> bool:
    return subject in state.signed_subjects


def blockers(state: State, entry: m.ApprovalRequest) -> list[m.Finding]:
    """Nobody should be asked to approve something that still fails its checks."""
    from .workflow import gate

    if entry.subject == "requirements":
        found = gate(state, m.Phase.REQUIREMENTS)
    elif entry.subject == "design":
        found = gate(state, m.Phase.DESIGN)
    elif entry.subject == "rules" and state.rules:
        from .rules import check_file

        found = check_file(state.store, state.rules)
    else:
        return []
    return [f for f in found if f.severity == "error" and f.rule != "gate.approval"]


def grant(store: Store, entry: m.ApprovalRequest, comment: str, passphrase: str | None = None) -> m.Approval:
    """Record an approval. Called only from the approve command and from the in-chat form."""
    state = State(store)
    if blockers(state, entry):
        raise DriverError("The content no longer passes its checks. Run validate and request approval again.")
    if needs_signature(state, entry.subject) and passphrase is None:
        raise DriverError(f"This approval must be signed. Run '{APPROVE_COMMAND}'.")
    approval = m.Approval(
        id=entry.id, subject=entry.subject, target=entry.target,
        content_hash=state.subject_hash(entry.subject, entry.target),
        channel="signed" if passphrase is not None else "in_chat",
        approver=getpass.getuser(), approved_at=now(), comment=comment[:1000], log_head=store.log_head(),
    )  # fmt: skip
    if passphrase is not None:
        approval = sign(store, approval, passphrase)
    store.put(approval)
    store.log("approved", entry.id, {"channel": approval.channel, "hash": approval.content_hash, "comment": approval.comment})
    return approval


def reject(store: Store, entry: m.ApprovalRequest, comment: str) -> None:
    store.delete(m.ApprovalRequest, entry.id)
    store.log("rejected", entry.id, comment[:1000])


def answer(store: Store, question_id: str, text: str, channel: str) -> None:
    question = store.get(m.Question, question_id)
    if not question or not text.strip():
        raise DriverError("The answer is empty.")
    text = text.strip()
    if text.isdigit() and 1 <= int(text) <= len(question.options):
        text = question.options[int(text) - 1]
    store.put(question.model_copy(update={"answer": text[:2000], "answered_by": getpass.getuser(), "channel": channel}))
    store.log("question_answered", question_id, {"answer": text[:2000], "channel": channel})
