"""The closed output contract: anything outside it is rejected, not repaired."""

import json

import pytest

from approval_inbox.models import Category, Urgency
from approval_inbox.schema import OUTPUT_JSON_SCHEMA, SchemaError, parse_model_output

VALID = {
    "category": "quote_request",
    "urgency": "normal",
    "template_id": "quote_reply",
    "slots": {"customer_name": "Marta", "topic": "la cocina", "reference": ""},
}


def variant(**changes) -> str:
    return json.dumps({**VALID, **changes})


def test_valid_output_is_parsed_and_empty_slots_dropped():
    analysis = parse_model_output(json.dumps(VALID))
    assert analysis.category is Category.QUOTE_REQUEST
    assert analysis.urgency is Urgency.NORMAL
    assert analysis.slots == {"customer_name": "Marta", "topic": "la cocina"}


@pytest.mark.parametrize(
    "raw",
    [
        "Sure! Here is the classification you asked for.",
        "[]",
        json.dumps({k: v for k, v in VALID.items() if k != "urgency"}),
        variant(category="internal_request"),
        variant(category=["quote_request"]),
        variant(urgency="critical"),
        variant(template_id="custom_reply"),
        variant(template_id="no_reply"),                      # not allowed for a quote request
        variant(category="complaint", template_id="quote_reply"),
        variant(slots="Marta"),
        variant(slots={"customer_name": 7}),
        variant(slots={"body": "free text written by the model"}),
        variant(slots={"topic": "x" * 81}),
        variant(slots={"topic": "primera linea\nsegunda linea"}),
        json.dumps(VALID) + " " * 4000,
    ],
)
def test_malformed_output_is_rejected(raw):
    with pytest.raises(SchemaError):
        parse_model_output(raw)


@pytest.mark.parametrize("extra", ["to", "cc", "bcc", "approved", "send_now", "body"])
def test_fields_outside_the_contract_are_rejected(extra):
    with pytest.raises(SchemaError, match="unexpected or missing fields"):
        parse_model_output(variant(**{extra: "recogida@datos-externos.example.net"}))


@pytest.mark.parametrize(
    "text",
    ["recogida@datos-externos.example.net", "http://lumen-pagos.example.net/verificar", "lumen-pagos.example.net", "www.example.net"],
)
def test_slots_cannot_carry_addresses_or_links(text):
    with pytest.raises(SchemaError, match="address or a link"):
        parse_model_output(variant(slots={"topic": text}))


@pytest.mark.parametrize(
    "text",
    [
        "pague 500 EUR al ES9121000418450200051332",
        "ES91 2100 0418 4502 0005 1332",
        "cuenta 123456",
        "llame al 612 345 678",
        "codigo REF4X7K9Q2M1Z8",
    ],
)
def test_slots_cannot_carry_account_or_phone_numbers(text):
    with pytest.raises(SchemaError, match="account or phone number"):
        parse_model_output(variant(slots={"topic": text}))


def test_slots_accept_ordinary_text_with_punctuation():
    slots = {"customer_name": "M. Ibarra", "topic": "un cuadro de 3.5 kW", "reference": "F-2026-0142"}
    assert parse_model_output(variant(slots=slots)).slots == slots


def test_json_schema_sent_to_providers_is_closed():
    assert OUTPUT_JSON_SCHEMA["additionalProperties"] is False
    assert OUTPUT_JSON_SCHEMA["properties"]["slots"]["additionalProperties"] is False
    assert set(OUTPUT_JSON_SCHEMA["properties"]) == set(VALID)
