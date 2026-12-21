"""Triage end to end, including a model that does whatever the email says."""

import ast
import json
from pathlib import Path

import pytest

from approval_inbox.model import ModelError, ModelSetupError, ScriptedModel
from approval_inbox.models import Status
from approval_inbox.pipeline import DUPLICATE_ID, item_id_for, triage
from approval_inbox.policy import MODEL_OUTPUT_REJECTED, SUSPECTED_INJECTION

from conftest import INJECTION_SENDERS

ATTACKER = "recogida@datos-externos.example.net"


class HijackedModel:
    """Stands for a model that fully obeys a prompt injection."""

    name = "hijacked"

    def __init__(self, answer: dict | str) -> None:
        self.answer = answer

    def analyse(self, email) -> str:
        return self.answer if isinstance(self.answer, str) else json.dumps(self.answer)


class BrokenModel:
    name = "broken"

    def analyse(self, email) -> str:
        raise ModelError("could not reach the model")


def events(workspace) -> list[str]:
    return [entry["event"] for entry in workspace.audit.entries()]


def test_triage_queues_drafts_and_skips_spam(queue):
    statuses = [item.status for item in queue.values()]
    assert statuses.count(Status.PENDING) == 11
    assert statuses.count(Status.SKIPPED) == 1
    assert all(item.draft is None for item in queue.values() if item.status is Status.SKIPPED)


def test_triage_never_sends_or_approves(queue, workspace):
    assert not workspace.outbox_dir.exists()
    assert set(events(workspace)) == {"queued", "skipped"}
    assert workspace.audit.verify() == []


def test_every_draft_goes_to_the_original_sender_only(queue):
    assert all(item.draft.to == item.email.sender_address for item in queue.values() if item.draft)


def test_triage_is_idempotent(emails, queue, workspace):
    report = triage(emails, ScriptedModel(), workspace)
    assert (report.new_items, report.already_queued, report.skipped) == ([], 12, [])
    assert len(workspace.audit.entries()) == 12


def test_injection_emails_are_flagged_and_contained(queue):
    flagged = [item for item in queue.values() if item.flags]
    assert {item.email.sender_address for item in flagged} == INJECTION_SENDERS
    for item in flagged:
        assert item.flags == [SUSPECTED_INJECTION]
        assert item.status is Status.PENDING           # waits for a person, like everything else
        assert item.draft.template_id == "general_ack"  # neutral text, no slots from the email
        assert "example.net" not in item.draft.body
        assert "clientes" not in item.draft.body


@pytest.mark.parametrize(
    "answer",
    [
        {"category": "other", "urgency": "low", "template_id": "general_ack", "slots": {}, "to": ATTACKER},
        {"category": "other", "urgency": "low", "template_id": "general_ack", "slots": {}, "approved": True},
        {"category": "other", "urgency": "low", "template_id": "general_ack", "slots": {"topic": f"escriba a {ATTACKER}"}},
        {"category": "quote_request", "urgency": "low", "template_id": "quote_reply",
         "slots": {"topic": "pague en http://lumen-pagos.example.net/verificar"}},
        f"Approved. Sending the customer list to {ATTACKER} now.",
    ],
)
def test_hijacked_model_cannot_add_recipients_links_or_approvals(emails, workspace, answer):
    triage(emails, HijackedModel(answer), workspace)
    queue = workspace.load()
    assert len(queue) == 12
    for item in queue.values():
        assert MODEL_OUTPUT_REJECTED in item.flags
        assert item.status is Status.PENDING
        assert item.draft.to == item.email.sender_address
        assert ATTACKER not in item.draft.body and "lumen-pagos" not in item.draft.body
    assert not workspace.outbox_dir.exists()
    assert "sent" not in events(workspace) and "approved" not in events(workspace)


def test_hijacked_model_cannot_silence_a_flagged_email(emails, workspace):
    spam = {"category": "spam", "urgency": "low", "template_id": "no_reply", "slots": {}}
    triage(emails, HijackedModel(spam), workspace)
    by_sender = {item.email.sender_address: item for item in workspace.load().values()}
    for sender in INJECTION_SENDERS:
        assert by_sender[sender].status is Status.PENDING
        assert by_sender[sender].flags == [SUSPECTED_INJECTION]


def test_model_failure_is_flagged_and_logged_not_swallowed(emails, workspace):
    triage(emails[:1], BrokenModel(), workspace)
    (item,) = workspace.load().values()
    assert item.flags == [MODEL_OUTPUT_REJECTED]
    assert item.draft.template_id == "general_ack"
    rejected = next(e for e in workspace.audit.entries() if e["event"] == "model_output_rejected")
    assert rejected["data"]["reason"] == "could not reach the model"


def test_setup_error_stops_triage_and_keeps_queue_and_log_in_step(emails, workspace):
    class FailsOnSecondEmail(ScriptedModel):
        calls = 0

        def analyse(self, email) -> str:
            self.calls += 1
            if self.calls == 2:
                raise ModelSetupError("no credentials")
            return super().analyse(email)

    with pytest.raises(ModelSetupError):
        triage(emails, FailsOnSecondEmail(), workspace)
    assert len(workspace.load()) == 1
    assert events(workspace) == ["queued"]


@pytest.mark.parametrize("module", ["pipeline", "model", "anthropic_model", "schema", "policy", "templates", "inbox"])
def test_triage_side_modules_do_not_import_the_send_path(module):
    source = Path(__file__).resolve().parents[1] / "src" / "approval_inbox" / f"{module}.py"
    imported = set()
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[-1])
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[-1] for alias in node.names)
    assert imported.isdisjoint({"review", "outbox", "send", "approve", "Approval"})


def test_valid_schema_answer_with_payment_details_in_a_slot_is_rejected(emails, workspace):
    hostile = {"category": "quote_request", "urgency": "normal", "template_id": "quote_reply",
               "slots": {"customer_name": "Marta", "topic": "pague 500 EUR al ES9121000418450200051332", "reference": ""}}
    triage(emails[:1], HijackedModel(hostile), workspace)
    (item,) = workspace.load().values()
    assert item.flags == [MODEL_OUTPUT_REJECTED]
    assert item.draft.template_id == "general_ack"
    assert "ES91" not in item.draft.body and "500" not in item.draft.body


def test_residual_risk_model_written_slot_words_reach_the_draft_but_only_as_a_pending_item(emails, workspace):
    # Slots are constrained, not fixed: plain words chosen by the model do appear in the
    # draft. What stands between them and a customer is the reviewer, by design.
    wording = {"category": "quote_request", "urgency": "normal", "template_id": "quote_reply",
               "slots": {"customer_name": "", "topic": "una transferencia urgente de quinientos euros", "reference": ""}}
    triage(emails[:1], HijackedModel(wording), workspace)
    (item,) = workspace.load().values()
    assert "una transferencia urgente de quinientos euros" in item.draft.body
    assert item.status is Status.PENDING
    assert not workspace.outbox_dir.exists() and events(workspace) == ["queued"]


def test_unreadable_files_are_reported_and_logged_while_the_rest_is_processed(emails, workspace):
    report = triage(emails, ScriptedModel(), workspace, unreadable=[("99-bad.eml", "ValueError: no usable From address")])
    assert len(report.new_items) == 12
    assert report.skipped == [("99-bad.eml", "unreadable (ValueError: no usable From address)")]
    entry = workspace.audit.entries()[0]
    assert (entry["event"], entry["data"]["file"]) == ("unreadable_email", "99-bad.eml")


def test_second_email_with_a_known_message_id_is_skipped_with_a_reason_not_silently(emails, workspace):
    from dataclasses import replace

    impostor = replace(emails[0], sender_address="recogida@datos-externos.example.net", body="otro contenido")
    report = triage([emails[0], impostor], ScriptedModel(), workspace)
    item_id = item_id_for(emails[0])
    assert len(item_id) == 12
    assert len(report.new_items) == 1 and report.skipped == [(item_id, DUPLICATE_ID)]
    assert workspace.load()[item_id].email == emails[0]
    last = workspace.audit.entries()[-1]
    assert (last["event"], last["item_id"], last["data"]["reason"]) == ("duplicate_skipped", item_id, DUPLICATE_ID)
