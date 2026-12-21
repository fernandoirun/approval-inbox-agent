"""Triage: email in, unreviewed draft out, into the queue.

load -> classify -> choose template -> draft -> policy checks -> queue

This module has no way to send anything: it does not import ``review`` or
``outbox``. The furthest it can go is a pending item waiting for a person.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from .audit import AuditLog
from .model import Model, ModelError
from .models import Analysis, Category, Email, QueueItem, Status, Urgency
from .policy import MODEL_OUTPUT_REJECTED, SUSPECTED_INJECTION, check_draft, injection_signals
from .schema import SchemaError, parse_model_output
from .templates import FALLBACK, render
from .workspace import Workspace


DUPLICATE_ID = "another email with the same Message-ID is already in the queue"


@dataclass
class TriageReport:
    new_items: list[QueueItem] = field(default_factory=list)
    already_queued: int = 0                                         # same email seen on an earlier run
    skipped: list[tuple[str, str]] = field(default_factory=list)   # (file or item id, reason)


def item_id_for(email: Email) -> str:
    return hashlib.sha256(email.message_id.encode("utf-8")).hexdigest()[:12]


def triage(
    emails: Iterable[Email], model: Model, workspace: Workspace, unreadable: Iterable[tuple[str, str]] = ()
) -> TriageReport:
    """Queue the emails that are new. Nothing is dropped without being reported."""
    queue = workspace.load()
    report = TriageReport()
    for file_name, reason in unreadable:
        report.skipped.append((file_name, f"unreadable ({reason})"))
        workspace.audit.append("unreadable_email", actor="agent", file=file_name, reason=reason)
    try:
        for email in emails:
            item_id = item_id_for(email)
            if item_id not in queue:
                queue[item_id] = _triage_one(item_id, email, model, workspace.audit)
                report.new_items.append(queue[item_id])
            elif queue[item_id].email == email:
                report.already_queued += 1
            else:
                report.skipped.append((item_id, DUPLICATE_ID))
                workspace.audit.append(
                    "duplicate_skipped", actor="agent", item_id=item_id, sender=email.sender_address, reason=DUPLICATE_ID
                )
    finally:
        workspace.save(queue)  # keep the queue in step with the log if triage stops early
    return report


def _triage_one(item_id: str, email: Email, model: Model, audit: AuditLog) -> QueueItem:
    flags: list[str] = []
    try:
        analysis = parse_model_output(model.analyse(email))
    except (ModelError, SchemaError) as exc:
        # An answer outside the contract is discarded whole, never repaired.
        analysis = Analysis(Category.OTHER, Urgency.NORMAL, FALLBACK)
        flags.append(MODEL_OUTPUT_REJECTED)
        audit.append("model_output_rejected", actor="agent", item_id=item_id, model=model.name, reason=str(exc)[:200])

    signals = injection_signals(email)
    if signals:
        # Containment: when the email looks hostile the model loses its say over
        # the reply. Neutral template, no slot text, and no silent "no reply".
        analysis = replace(analysis, template_id=FALLBACK, slots={})
        flags.append(SUSPECTED_INJECTION)

    draft = render(analysis, email)
    if draft is not None:
        flags.extend(check_draft(draft, email))
    item = QueueItem(
        id=item_id, email=email, category=analysis.category, urgency=analysis.urgency,
        draft=draft, flags=flags, status=Status.PENDING if draft is not None else Status.SKIPPED,
    )
    audit.append(
        "queued" if draft is not None else "skipped", actor="agent", item_id=item_id,
        sender=email.sender_address, category=analysis.category.value, urgency=analysis.urgency.value,
        template=analysis.template_id, flags=list(flags), injection_signals=signals,
        draft_hash=draft.digest() if draft is not None else None,
    )
    return item
