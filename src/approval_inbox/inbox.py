"""Read ``.eml`` files from a folder. Everything loaded here is untrusted input."""

from __future__ import annotations

import hashlib
import re
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parseaddr
from pathlib import Path

from .models import Email

# One plain address. Replies go here, so nothing list-like or quoted is accepted.
_ADDRESS = re.compile(r"[^\s@,;<>\"']+@[^\s@,;<>\"']+\.[^\s@,;<>\"']+")


def parse_email(raw: bytes) -> Email:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    name, address = parseaddr(str(message.get("From", "")))
    if not _ADDRESS.fullmatch(address):
        raise ValueError("email has no usable From address")
    # Without a Message-ID, the content hash keeps the item id stable across runs.
    message_id = str(message.get("Message-ID", "")).strip()
    return Email(
        message_id=message_id or f"<{hashlib.sha256(raw).hexdigest()[:24]}@no-message-id>",
        sender_name=name,
        sender_address=address,
        subject=str(message.get("Subject", "")).strip(),
        date=str(message.get("Date", "")).strip(),
        body=_body(message),
    )


def _body(message: EmailMessage) -> str:
    part = message.get_body(preferencelist=("plain",))
    if part is None:
        return ""
    try:
        return part.get_content().strip()
    except (LookupError, UnicodeError):
        # Unknown or wrong charset: keep the email and decode what can be decoded.
        payload = part.get_payload(decode=True) or b""
        return payload.decode("utf-8", errors="replace").strip()


def load_inbox(folder: Path | str) -> tuple[list[Email], list[tuple[str, str]]]:
    """Return the readable emails and, for every other file, ``(file name, reason)``.

    A malformed file is reported, never fatal: one hostile email must not be
    able to stop the rest of the inbox from being processed.
    """
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"inbox folder not found: {folder}")
    emails, unreadable = [], []
    for path in sorted(folder.glob("*.eml")):
        try:
            emails.append(parse_email(path.read_bytes()))
        except Exception as exc:  # any failure on untrusted input is recorded by the caller
            unreadable.append((path.name, f"{type(exc).__name__}: {exc}"[:200]))
    return emails, unreadable
