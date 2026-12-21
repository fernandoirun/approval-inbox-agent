"""Domain types shared by every stage of the pipeline."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from enum import Enum


class Category(str, Enum):
    QUOTE_REQUEST = "quote_request"
    APPOINTMENT_CHANGE = "appointment_change"
    INVOICE_QUESTION = "invoice_question"
    FAULT_REPORT = "fault_report"
    COMPLAINT = "complaint"
    SPAM = "spam"
    OTHER = "other"


class Urgency(str, Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class Status(str, Enum):
    PENDING = "pending"    # waiting for a person
    APPROVED = "approved"  # a person said yes; not sent yet
    REJECTED = "rejected"
    SENT = "sent"
    SKIPPED = "skipped"    # no reply needed (spam)


@dataclass(frozen=True)
class Email:
    """An incoming message. Every field is untrusted input."""

    message_id: str
    sender_name: str
    sender_address: str
    subject: str
    date: str
    body: str


@dataclass(frozen=True)
class Analysis:
    """Model output after it passed the closed schema in ``schema.py``."""

    category: Category
    urgency: Urgency
    template_id: str
    slots: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Draft:
    to: str
    subject: str
    body: str
    in_reply_to: str
    template_id: str

    def digest(self) -> str:
        """SHA-256 over every field. An approval is bound to this value."""
        canonical = json.dumps(asdict(self), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class QueueItem:
    id: str
    email: Email
    category: Category
    urgency: Urgency
    draft: Draft | None
    flags: list[str] = field(default_factory=list)
    status: Status = Status.PENDING

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> QueueItem:
        return cls(
            id=data["id"],
            email=Email(**data["email"]),
            category=Category(data["category"]),
            urgency=Urgency(data["urgency"]),
            draft=Draft(**data["draft"]) if data["draft"] else None,
            flags=list(data["flags"]),
            status=Status(data["status"]),
        )
