"""Simulated sending: an approved draft becomes an ``.eml`` file in ``outbox/``.

``send`` is the only function that writes there, and it refuses unless it is
given an ``Approval`` that matches the item, the exact draft and a recorded
decision in an intact audit log. A real SMTP client would sit behind the same
checks.

Delivery is logged before ("sending") and after ("sent"). If a run stops in
between, the retry finds the delivered file and completes the record instead of
delivering again. A real transport cannot be inspected like a file: there, a
"sending" entry without "sent" would have to be resolved by a person.
"""

from __future__ import annotations

import os
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

from .audit import AuditLog
from .models import QueueItem, Status
from .review import Approval
from .templates import BUSINESS_ADDRESS, BUSINESS_NAME
from .workspace import Workspace


# Python 3.11 folds a 64-character hash onto its own line and reads it back with
# a leading space, so the retry check would not recognise its own message.
# 998 is the hard line limit of RFC 5322.
_DELIVERY_POLICY = policy.default.clone(max_line_length=998)


class SendRefused(Exception):
    """The send was not authorised. Nothing was written to the outbox."""


def _authorise(item: QueueItem, approval: object, audit: AuditLog) -> Approval:
    if not isinstance(approval, Approval):
        raise SendRefused("no approval from a reviewer")
    if item.draft is None or item.status is not Status.APPROVED:
        raise SendRefused(f"item is {item.status.value}, not approved")
    if approval.item_id != item.id:
        raise SendRefused("the approval belongs to a different item")
    if approval.draft_hash != item.draft.digest():
        raise SendRefused("the draft changed after it was approved")
    if item.draft.to.strip().casefold() != item.email.sender_address.strip().casefold():
        raise SendRefused("the recipient is not the original sender")
    if audit.verify():
        raise SendRefused("the audit log chain is broken")
    entries = [entry for entry in audit.entries() if entry.get("item_id") == item.id]
    recorded = any(
        entry["event"] == "approved"
        and entry["hash"] == approval.log_entry_hash
        and entry["actor"] == approval.reviewer
        and entry["data"].get("draft_hash") == approval.draft_hash
        for entry in entries
    )
    if not recorded:
        raise SendRefused("the approval is not recorded in the audit log")
    if any(entry["event"] == "sent" for entry in entries):
        raise SendRefused("this item was already sent")
    return approval


def send(item: QueueItem, approval: Approval | None, workspace: Workspace) -> Path:
    """Write the approved draft to the outbox and log it, or raise ``SendRefused``."""
    try:
        approval = _authorise(item, approval, workspace.audit)
    except SendRefused as exc:
        workspace.audit.append("send_refused", actor="system", item_id=item.id, reason=str(exc))
        raise

    workspace.outbox_dir.mkdir(parents=True, exist_ok=True)
    path = workspace.outbox_dir / f"{item.id}.eml"
    details = {"draft_hash": approval.draft_hash, "to": item.draft.to, "approved_by": approval.reviewer, "file": path.name}
    if path.exists():
        # An earlier attempt delivered the message and stopped before logging it.
        # Do not deliver twice: check it is the approved draft and finish the record.
        delivered = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        if delivered["X-Draft-SHA256"] != approval.draft_hash:
            reason = "the outbox already holds a different message for this item"
            workspace.audit.append("send_refused", actor="system", item_id=item.id, reason=reason)
            raise SendRefused(reason)
    else:
        workspace.audit.append("sending", actor="system", item_id=item.id, **details)
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(_build_message(item, approval).as_bytes(policy=_DELIVERY_POLICY))
        os.replace(temporary, path)  # the message appears whole or not at all
    workspace.audit.append("sent", actor="system", item_id=item.id, **details)
    item.status = Status.SENT
    return path


def _build_message(item: QueueItem, approval: Approval) -> EmailMessage:
    message = EmailMessage()
    message["From"] = f"{BUSINESS_NAME} <{BUSINESS_ADDRESS}>"
    message["To"] = item.draft.to
    message["Subject"] = item.draft.subject
    message["In-Reply-To"] = item.draft.in_reply_to
    message["X-Approved-By"] = approval.reviewer
    message["X-Draft-SHA256"] = approval.draft_hash
    message.set_content(item.draft.body)
    return message
