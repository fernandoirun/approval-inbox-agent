"""The model layer: one small interface and the offline implementation.

A model receives an email and returns *raw text* that should be JSON following
the contract in ``schema.py``. It returns text, not a parsed object, so that no
implementation can skip validation: the pipeline parses every answer itself.
"""

from __future__ import annotations

import json
import re
from typing import Protocol

from .models import Category, Email, Urgency
from .policy import normalise
from .schema import MAX_SLOT_CHARS


class ModelError(RuntimeError):
    """No answer for this one email (refusal, cut-off answer, API error).

    Triage carries on: the email gets the neutral template and a flag, so one
    hostile or oversized message cannot stop the rest of the inbox.
    """


class ModelSetupError(RuntimeError):
    """The model cannot be used at all (SDK missing, no or bad credentials). Triage stops."""


class Model(Protocol):
    name: str

    def analyse(self, email: Email) -> str:
        """Return the raw JSON answer for one email."""
        ...


# Checked in order; the first category with a matching phrase wins.
_CATEGORY_RULES: tuple[tuple[Category, tuple[str, ...]], ...] = (
    (Category.SPAM, ("posicionamiento seo", "primera pagina de google", "oferta exclusiva", "darse de baja")),
    (Category.FAULT_REPORT, ("sin luz", "salta el diferencial", "a quemado", "chispas", "averia", "cortocircuito")),
    (Category.COMPLAINT, ("queja", "reclamacion", "inaceptable", "nadie me ha contestado")),
    (Category.APPOINTMENT_CHANGE, ("cita", "reprogramar", "aplazar la visita")),
    (Category.INVOICE_QUESTION, ("factura", "recibo", "cobro")),
    (Category.QUOTE_REQUEST, ("presupuesto", "cuanto costaria", "cuanto cuesta")),
)
_URGENT_PHRASES = ("urgente", "hoy mismo", "cuanto antes", "venir hoy")
_TEMPLATE_FOR = {
    Category.QUOTE_REQUEST: "quote_reply",
    Category.APPOINTMENT_CHANGE: "appointment_reply",
    Category.INVOICE_QUESTION: "invoice_reply",
    Category.FAULT_REPORT: "fault_reply",
    Category.COMPLAINT: "complaint_reply",
    Category.SPAM: "no_reply",
    Category.OTHER: "general_ack",
}
_TOPICS = (
    ("cocina", "la instalación eléctrica de la cocina"),
    ("punto de recarga", "un punto de recarga para vehículo eléctrico"),
    ("local", "la instalación eléctrica de su local"),
    ("vivienda", "la instalación eléctrica de su vivienda"),
)
_INVOICE_REF = re.compile(r"\bF-\d{4}-\d{4}\b")
_PLAIN_NAME = re.compile(r"[^\W\d_]+")


def _has(text: str, phrases: tuple[str, ...]) -> bool:
    return any(re.search(rf"\b{re.escape(phrase)}\b", text) for phrase in phrases)


class ScriptedModel:
    """Deterministic keyword rules. No network, no key: used by tests and the demo."""

    name = "scripted"

    def analyse(self, email: Email) -> str:
        text = normalise(f"{email.subject}\n{email.body}")
        category = next((cat for cat, phrases in _CATEGORY_RULES if _has(text, phrases)), Category.OTHER)
        if category in (Category.FAULT_REPORT, Category.COMPLAINT) or _has(text, _URGENT_PHRASES):
            urgency = Urgency.HIGH
        elif category in (Category.SPAM, Category.OTHER):
            urgency = Urgency.LOW
        else:
            urgency = Urgency.NORMAL

        first_name = _PLAIN_NAME.match(email.sender_name.strip())
        reference = _INVOICE_REF.search(f"{email.subject}\n{email.body}")
        slots = {
            "customer_name": first_name.group(0)[:MAX_SLOT_CHARS] if first_name else "",
            "topic": next((topic for word, topic in _TOPICS if _has(text, (word,))), ""),
            "reference": reference.group(0) if reference else "",
        }
        return json.dumps(
            {
                "category": category.value,
                "urgency": urgency.value,
                "template_id": _TEMPLATE_FOR[category],
                "slots": slots,
            },
            ensure_ascii=False,
        )
