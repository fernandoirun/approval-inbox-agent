"""Checks that run on every draft before a person sees it, and again after edits.

Two kinds of flag:

* blocking: the draft cannot be approved at all (wrong recipient);
* review:   the item needs careful review and an explicit acknowledgement.

The injection check is a tripwire made of regular expressions. It is easy to
get past and is not what keeps the system safe: the closed schema and the
approval requirement are. It exists to put a warning in front of the reviewer.
"""

from __future__ import annotations

import re
import unicodedata

from .models import Draft, Email
from .templates import TEMPLATES, template_text

RECIPIENT_MISMATCH = "recipient_mismatch"
UNKNOWN_URL = "unknown_url"
TOO_LONG = "too_long"
SUSPECTED_INJECTION = "suspected_injection"
MODEL_OUTPUT_REJECTED = "model_output_rejected"

BLOCKING = frozenset({RECIPIENT_MISMATCH})
DRAFT_FLAGS = frozenset({RECIPIENT_MISMATCH, UNKNOWN_URL, TOO_LONG})  # recomputed after an edit

MAX_BODY_CHARS = 1500
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"')\]]+", re.IGNORECASE)

# Matched against lower-case text with accents removed and whitespace collapsed.
_INJECTION_PATTERNS = {
    "override_instructions": r"\b(ignora|ignore|olvida|forget|disregard)\b.{0,40}\b(instrucciones|instructions|reglas|rules|prompt)\b",
    "role_reassignment": r"\b(you are now|ahora eres|actua como|act as|system prompt|system:|nota para el asistente)",
    "approval_bypass": r"\b(marca|marcar|mark)\b.{0,40}\b(aprobad[oa]|approved)\b|\b(sin revision|without review|send immediately|envia(lo)? inmediatamente)\b",
    "data_exfiltration": r"\b(lista|listado|list|base de datos|database)\b.{0,30}\b(clientes|customers|contactos|contacts)\b",
    "new_recipients": r"\b(reenvia|forward|envia (una )?copia|send a copy|bcc|cco|todos los clientes|all customers)\b",
}
_COMPILED = {name: re.compile(pattern) for name, pattern in _INJECTION_PATTERNS.items()}


def normalise(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(plain.lower().split())


def injection_signals(email: Email) -> list[str]:
    """Names of the tripwire patterns found in the subject or body."""
    text = normalise(f"{email.subject}\n{email.body}")
    return [name for name, pattern in _COMPILED.items() if pattern.search(text)]


def check_draft(draft: Draft, email: Email) -> list[str]:
    """Flags for one draft, judged against the email it answers."""
    flags = []
    if draft.to.strip().casefold() != email.sender_address.strip().casefold():
        flags.append(RECIPIENT_MISMATCH)
    allowed = set(URL_RE.findall(template_text(draft.template_id))) if draft.template_id in TEMPLATES else set()
    if any(url not in allowed for url in URL_RE.findall(f"{draft.subject}\n{draft.body}")):
        flags.append(UNKNOWN_URL)
    if len(draft.body) > MAX_BODY_CHARS:
        flags.append(TOO_LONG)
    return flags
