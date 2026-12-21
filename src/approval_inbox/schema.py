"""The output contract. Whatever a model returns is parsed here or rejected.

A model's answer is treated like any other outside input: it is text until it
has passed ``parse_model_output``. The contract is closed on purpose: there is
no field for recipients or for "approved", and the only text a model writes is
three short slots. That text is constrained here (no addresses, links or long
numbers) but it is still model-written, so the reviewer always reads it.
"""

from __future__ import annotations

import json
import re

from .models import Analysis, Category, Urgency
from .templates import ALLOWED_TEMPLATES, TEMPLATE_IDS

MAX_RAW_CHARS = 4000
MAX_SLOT_CHARS = 80
SLOT_NAMES = ("customer_name", "topic", "reference")
_FIELDS = frozenset({"category", "urgency", "template_id", "slots"})
# Slots are short plain text: no addresses, no links, nothing shaped like a domain.
_LINK_LIKE = re.compile(r"@|://|\.[^\W\d_]")
# Nor anything shaped like an account, card or phone number: a run of six digits,
# a long token mixing letters and digits, or many digits spread over the slot.
_NUMBER_LIKE = re.compile(r"\d{6,}|\b(?=\w*\d)(?=\w*[^\W\d_])\w{12,}\b")
MAX_SLOT_DIGITS = 8  # enough for an invoice reference such as F-2026-0142

# JSON Schema sent to providers that support structured output. It mirrors the
# checks below, but the code never relies on the provider enforcing it.
OUTPUT_JSON_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": [c.value for c in Category]},
        "urgency": {"type": "string", "enum": [u.value for u in Urgency]},
        "template_id": {"type": "string", "enum": list(TEMPLATE_IDS)},
        "slots": {
            "type": "object",
            "properties": {name: {"type": "string"} for name in SLOT_NAMES},
            "required": list(SLOT_NAMES),
            "additionalProperties": False,
        },
    },
    "required": sorted(_FIELDS),
    "additionalProperties": False,
}


class SchemaError(ValueError):
    """The model output does not follow the contract."""


def parse_model_output(raw: str) -> Analysis:
    if not isinstance(raw, str):
        raise SchemaError("model output is not text")
    if len(raw) > MAX_RAW_CHARS:
        raise SchemaError("model output is too long")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SchemaError("model output is not valid JSON") from exc
    if not isinstance(data, dict):
        raise SchemaError("model output is not a JSON object")
    if set(data) != _FIELDS:
        raise SchemaError(f"unexpected or missing fields: {sorted(set(data) ^ _FIELDS)}")

    category = _enum(Category, data["category"], "category")
    urgency = _enum(Urgency, data["urgency"], "urgency")
    template_id = data["template_id"]
    if not isinstance(template_id, str) or template_id not in ALLOWED_TEMPLATES[category]:
        raise SchemaError(f"template not allowed for category {category.value}")
    return Analysis(category, urgency, template_id, _slots(data["slots"]))


def _enum(enum_type, value: object, field_name: str):
    if not isinstance(value, str):
        raise SchemaError(f"{field_name} is not a string")
    try:
        return enum_type(value)
    except ValueError:
        raise SchemaError(f"{field_name} is not one of the allowed values") from None


def _slots(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or not set(value) <= set(SLOT_NAMES):
        raise SchemaError("slots must be an object with known slot names only")
    for name, text in value.items():
        if not isinstance(text, str):
            raise SchemaError(f"slot {name} is not a string")
        if len(text) > MAX_SLOT_CHARS or not text.isprintable():
            raise SchemaError(f"slot {name} is too long or has control characters")
        if _LINK_LIKE.search(text):
            raise SchemaError(f"slot {name} looks like an address or a link")
        if _NUMBER_LIKE.search(text) or sum(ch.isdigit() for ch in text) > MAX_SLOT_DIGITS:
            raise SchemaError(f"slot {name} looks like an account or phone number")
    return {name: text.strip() for name, text in value.items() if text.strip()}
