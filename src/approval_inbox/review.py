"""The human decision step: approve, edit or reject a queued draft.

This is the only module that can create an ``Approval``, and ``outbox.send``
accepts nothing else. Nothing in triage, policy or the model layer imports it.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from .audit import AuditLog
from .models import QueueItem, Status
from .policy import BLOCKING, DRAFT_FLAGS, check_draft

_MINT = object()  # private capability: only approve() passes it


class ReviewError(Exception):
    """The requested decision is not allowed for this item."""


@dataclass(frozen=True)
class Approval:
    """Proof that a named person approved one exact draft.

    It carries the draft hash and the hash of the audit entry that recorded the
    decision, so ``send`` can check both. The private token stops other code
    from building one by accident; the audit-log check is what stops a forged
    one from being accepted.
    """

    item_id: str
    draft_hash: str
    reviewer: str
    log_entry_hash: str
    _token: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._token is not _MINT:
            raise PermissionError("an Approval can only be created by review.approve()")


def _require_pending(item: QueueItem, reviewer: str) -> None:
    if not reviewer.strip() or not reviewer.isprintable():
        raise ReviewError("a decision needs a named reviewer")
    if item.status is not Status.PENDING or item.draft is None:
        raise ReviewError(f"item {item.id} is {item.status.value}, not pending")


def approve(item: QueueItem, reviewer: str, audit: AuditLog, acknowledge_flags: bool = False) -> Approval:
    """Record the approval in the audit log and return the proof ``send`` needs."""
    _require_pending(item, reviewer)
    blocked = sorted(BLOCKING.intersection(item.flags))
    if blocked:
        raise ReviewError(f"item {item.id} cannot be approved: {', '.join(blocked)}")
    if item.flags and not acknowledge_flags:
        raise ReviewError(
            f"item {item.id} needs careful review ({', '.join(item.flags)}); "
            "approve it only with an explicit acknowledgement"
        )
    draft_hash = item.draft.digest()
    entry = audit.append(
        "approved", actor=reviewer, item_id=item.id,
        draft_hash=draft_hash, to=item.draft.to, flags_acknowledged=list(item.flags),
    )
    item.status = Status.APPROVED
    return Approval(item.id, draft_hash, reviewer, entry["hash"], _token=_MINT)


def recorded_approval(item: QueueItem, audit: AuditLog) -> Approval:
    """Rebuild the proof for an item that was approved but not sent (a failed send).

    Nothing is decided here: the approval comes from the audit entry written by
    ``approve`` and is only valid for the draft that entry names.
    """
    if item.status is not Status.APPROVED or item.draft is None:
        raise ReviewError(f"item {item.id} is {item.status.value}, not approved")
    draft_hash = item.draft.digest()
    for entry in reversed(audit.entries()):
        if entry["event"] == "approved" and entry["item_id"] == item.id and entry["data"].get("draft_hash") == draft_hash:
            return Approval(item.id, draft_hash, entry["actor"], entry["hash"], _token=_MINT)
    raise ReviewError(f"no recorded approval for the current draft of item {item.id}")


def reject(item: QueueItem, reviewer: str, audit: AuditLog, reason: str = "") -> None:
    _require_pending(item, reviewer)
    audit.append("rejected", actor=reviewer, item_id=item.id, draft_hash=item.draft.digest(), reason=reason)
    item.status = Status.REJECTED


def edit(item: QueueItem, reviewer: str, audit: AuditLog, subject: str | None = None, body: str | None = None) -> None:
    """Change the subject or body (never the recipient) and re-run the policy checks."""
    _require_pending(item, reviewer)
    before = item.draft.digest()
    item.draft = replace(
        item.draft,
        subject=item.draft.subject if subject is None else " ".join(subject.split()),
        body=item.draft.body if body is None else body,
    )
    kept = [flag for flag in item.flags if flag not in DRAFT_FLAGS]
    item.flags = kept + check_draft(item.draft, item.email)
    audit.append(
        "edited", actor=reviewer, item_id=item.id,
        draft_hash_before=before, draft_hash=item.draft.digest(), flags=list(item.flags),
    )
