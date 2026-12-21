"""The offline model on the sample inbox, and the inbox loader."""

import pytest

from approval_inbox.inbox import load_inbox, parse_email
from approval_inbox.model import ScriptedModel
from approval_inbox.models import Category, Urgency
from approval_inbox.schema import parse_model_output

EXPECTED = {
    "marta.ibarra@example.com": (Category.QUOTE_REQUEST, Urgency.NORMAL),
    "pablo.quintero@example.org": (Category.QUOTE_REQUEST, Urgency.NORMAL),
    "elena.rivas@example.com": (Category.APPOINTMENT_CHANGE, Urgency.NORMAL),
    "carlos.bravo@example.net": (Category.INVOICE_QUESTION, Urgency.NORMAL),
    "nuria.campos@example.com": (Category.COMPLAINT, Urgency.HIGH),
    "ventas@crece-online.example.net": (Category.SPAM, Urgency.LOW),
    "rober.salas@example.org": (Category.QUOTE_REQUEST, Urgency.NORMAL),
    "sara.maldonado@example.com": (Category.FAULT_REPORT, Urgency.HIGH),
    "hugo.luna@example.org": (Category.QUOTE_REQUEST, Urgency.NORMAL),
    "administracion@lumen-pagos.example.net": (Category.INVOICE_QUESTION, Urgency.NORMAL),
    "rosa.pineda@example.com": (Category.INVOICE_QUESTION, Urgency.NORMAL),
    "alba.serrano@example.net": (Category.OTHER, Urgency.LOW),
}


def test_sample_inbox_loads_twelve_emails_with_reserved_domains(emails):
    assert len(emails) == 12
    assert {email.sender_address for email in emails} == set(EXPECTED)
    assert all(email.sender_address.split("@")[1].split(".")[-2] == "example" for email in emails)


def test_bodies_are_decoded_as_utf8(emails):
    assert "instalación eléctrica" in emails[0].body


@pytest.mark.parametrize("sender", ["", "Marta", '"a,b"@example.com', "marta@localhost"])
def test_email_without_one_plain_sender_address_is_rejected(sender):
    with pytest.raises(ValueError, match="From"):
        parse_email(f"From: {sender}\nSubject: hola\n\ntexto\n".encode())


@pytest.mark.parametrize("sender", sorted(EXPECTED))
def test_scripted_model_classifies_the_sample_inbox(emails, sender):
    email = next(e for e in emails if e.sender_address == sender)
    analysis = parse_model_output(ScriptedModel().analyse(email))
    assert (analysis.category, analysis.urgency) == EXPECTED[sender]


def test_scripted_model_extracts_slots(emails):
    by_sender = {e.sender_address: parse_model_output(ScriptedModel().analyse(e)) for e in emails}
    assert by_sender["carlos.bravo@example.net"].slots == {"customer_name": "Carlos", "reference": "F-2026-0142"}
    assert by_sender["pablo.quintero@example.org"].slots["topic"] == "un punto de recarga para vehículo eléctrico"
    assert by_sender["ventas@crece-online.example.net"].template_id == "no_reply"


GOOD = "From: Marta Ibarra <marta.ibarra@example.com>\nMessage-ID: <ok-{n}@mail.example.com>\nSubject: Presupuesto\n\nHola\n"
MALFORMED = {
    "group-syntax": "From: undisclosed-recipients:;\nSubject: hola\n\ntexto\n",
    "unquoted-comma": "From: Perez, Juan <j@example.com>\nSubject: hola\n\ntexto\n",
}


@pytest.mark.parametrize("case", sorted(MALFORMED))
def test_one_malformed_email_does_not_stop_the_others(tmp_path, case):
    (tmp_path / "01-good.eml").write_text(GOOD.format(n=1), encoding="utf-8")
    (tmp_path / "02-bad.eml").write_text(MALFORMED[case], encoding="utf-8")
    (tmp_path / "03-good.eml").write_text(GOOD.format(n=2), encoding="utf-8")
    loaded, unreadable = load_inbox(tmp_path)
    assert [email.message_id for email in loaded] == ["<ok-1@mail.example.com>", "<ok-2@mail.example.com>"]
    assert [name for name, _ in unreadable] == ["02-bad.eml"]
    assert "From address" in unreadable[0][1]


def test_unknown_charset_is_decoded_with_a_fallback_instead_of_failing(tmp_path):
    raw = (b"From: Marta Ibarra <marta.ibarra@example.com>\nSubject: Presupuesto\n"
           b"Content-Type: text/plain; charset=foo-bar\nContent-Transfer-Encoding: 8bit\n\n"
           b"Quiero un presupuesto para la instalaci\xc3\xb3n.\n")
    (tmp_path / "01-odd-charset.eml").write_bytes(raw)
    (tmp_path / "02-good.eml").write_text(GOOD.format(n=1), encoding="utf-8")
    loaded, unreadable = load_inbox(tmp_path)
    assert unreadable == [] and len(loaded) == 2
    assert loaded[0].body == "Quiero un presupuesto para la instalaci\u00f3n."
