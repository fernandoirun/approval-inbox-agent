"""The human decision step and the only path to the outbox."""

from dataclasses import replace
from email import policy
from email.parser import BytesParser

import pytest

from approval_inbox.models import Status
from approval_inbox.outbox import SendRefused, send
from approval_inbox.policy import RECIPIENT_MISMATCH, SUSPECTED_INJECTION, UNKNOWN_URL
from approval_inbox import review
from approval_inbox.review import Approval, ReviewError, approve, edit, recorded_approval, reject

REVIEWER = "ana"


def last_event(workspace) -> dict:
    return workspace.audit.entries()[-1]


def outbox_files(workspace) -> list:
    return list(workspace.outbox_dir.glob("*.eml")) if workspace.outbox_dir.exists() else []


def test_approved_draft_is_written_to_the_outbox_and_logged(clean_item, workspace):
    approval = approve(clean_item, REVIEWER, workspace.audit)
    path = send(clean_item, approval, workspace)

    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    assert message["To"] == clean_item.email.sender_address
    assert message["X-Approved-By"] == REVIEWER
    assert message["X-Draft-SHA256"] == clean_item.draft.digest()
    assert message.get_content().strip() == clean_item.draft.body
    assert clean_item.status is Status.SENT
    assert last_event(workspace)["event"] == "sent"
    assert last_event(workspace)["data"]["draft_hash"] == clean_item.draft.digest()
    assert [e["event"] for e in workspace.audit.entries()][-3:] == ["approved", "sending", "sent"]
    assert [p.name for p in workspace.outbox_dir.iterdir()] == [f"{clean_item.id}.eml"]  # no temporary file left


def test_approval_is_recorded_with_who_what_and_hash(clean_item, workspace):
    approval = approve(clean_item, REVIEWER, workspace.audit)
    entry = last_event(workspace)
    assert (entry["event"], entry["actor"], entry["item_id"]) == ("approved", REVIEWER, clean_item.id)
    assert entry["data"]["draft_hash"] == approval.draft_hash == clean_item.draft.digest()
    assert entry["hash"] == approval.log_entry_hash
    assert entry["ts"]


@pytest.mark.parametrize("not_an_approval", [None, True, "approved", {"approved": True}])
def test_send_refuses_without_an_approval(clean_item, workspace, not_an_approval):
    with pytest.raises(SendRefused, match="no approval"):
        send(clean_item, not_an_approval, workspace)
    assert outbox_files(workspace) == []
    assert clean_item.status is Status.PENDING
    assert last_event(workspace)["event"] == "send_refused"


def test_approval_cannot_be_constructed_outside_the_review_step(clean_item):
    with pytest.raises(PermissionError):
        Approval(clean_item.id, clean_item.draft.digest(), REVIEWER, "0" * 64)


def test_forged_approval_is_refused_because_no_decision_was_logged(clean_item, workspace):
    # Python cannot make the private token unreachable; the audit log is what counts.
    clean_item.status = Status.APPROVED
    forged = Approval(clean_item.id, clean_item.draft.digest(), "mallory", "f" * 64, _token=review._MINT)
    with pytest.raises(SendRefused, match="not recorded in the audit log"):
        send(clean_item, forged, workspace)
    assert outbox_files(workspace) == []


def test_send_refuses_a_draft_changed_after_approval(clean_item, workspace):
    approval = approve(clean_item, REVIEWER, workspace.audit)
    clean_item.draft = replace(clean_item.draft, body=clean_item.draft.body + "\nhttp://lumen-pagos.example.net")
    with pytest.raises(SendRefused, match="changed after it was approved"):
        send(clean_item, approval, workspace)
    assert outbox_files(workspace) == []


def test_send_refuses_a_recipient_swapped_after_approval(clean_item, workspace):
    approval = approve(clean_item, REVIEWER, workspace.audit)
    clean_item.draft = replace(clean_item.draft, to="recogida@datos-externos.example.net")
    with pytest.raises(SendRefused):
        send(clean_item, approval, workspace)
    assert outbox_files(workspace) == []


def test_send_refuses_a_recipient_that_is_not_the_sender_even_if_approved(clean_item, workspace):
    # The draft is altered before review and the flag is missing: send() still checks.
    clean_item.draft = replace(clean_item.draft, to="recogida@datos-externos.example.net")
    approval = approve(clean_item, REVIEWER, workspace.audit)
    with pytest.raises(SendRefused, match="not the original sender"):
        send(clean_item, approval, workspace)
    assert outbox_files(workspace) == []


def test_approval_for_one_item_does_not_send_another(queue, workspace):
    first, second = [item for item in queue.values() if item.status is Status.PENDING and not item.flags][:2]
    approval = approve(first, REVIEWER, workspace.audit)
    approve(second, REVIEWER, workspace.audit)
    with pytest.raises(SendRefused, match="different item"):
        send(second, approval, workspace)


def test_an_item_is_sent_at_most_once(clean_item, workspace):
    approval = approve(clean_item, REVIEWER, workspace.audit)
    send(clean_item, approval, workspace)
    with pytest.raises(SendRefused):
        send(clean_item, approval, workspace)
    clean_item.status = Status.APPROVED  # even if the queue file is edited by hand
    with pytest.raises(SendRefused, match="already sent"):
        send(clean_item, approval, workspace)
    assert len(outbox_files(workspace)) == 1


def test_send_refuses_when_the_approval_is_missing_from_the_log(clean_item, workspace):
    approval = approve(clean_item, REVIEWER, workspace.audit)
    lines = workspace.audit.path.read_text(encoding="utf-8").splitlines(keepends=True)
    workspace.audit.path.write_text("".join(lines[:-1]), encoding="utf-8")  # drop the approval entry
    with pytest.raises(SendRefused, match="not recorded"):
        send(clean_item, approval, workspace)


def test_send_refuses_when_the_audit_log_was_tampered_with(clean_item, workspace):
    approval = approve(clean_item, REVIEWER, workspace.audit)
    text = workspace.audit.path.read_text(encoding="utf-8")
    workspace.audit.path.write_text(text.replace('"category": "spam"', '"category": "other"'), encoding="utf-8")
    with pytest.raises(SendRefused, match="chain is broken"):
        send(clean_item, approval, workspace)
    assert outbox_files(workspace) == []


def test_flagged_draft_needs_an_explicit_acknowledgement(flagged_item, workspace):
    with pytest.raises(ReviewError, match="careful review"):
        approve(flagged_item, REVIEWER, workspace.audit)
    assert flagged_item.status is Status.PENDING

    approve(flagged_item, REVIEWER, workspace.audit, acknowledge_flags=True)
    assert last_event(workspace)["data"]["flags_acknowledged"] == [SUSPECTED_INJECTION]


def test_blocking_flag_cannot_be_acknowledged_away(clean_item, workspace):
    clean_item.flags = [RECIPIENT_MISMATCH]
    with pytest.raises(ReviewError, match="cannot be approved"):
        approve(clean_item, REVIEWER, workspace.audit, acknowledge_flags=True)


def test_reject_is_final_and_logged(flagged_item, workspace):
    reject(flagged_item, REVIEWER, workspace.audit, reason="prompt injection attempt")
    assert flagged_item.status is Status.REJECTED
    assert last_event(workspace)["data"]["reason"] == "prompt injection attempt"
    with pytest.raises(ReviewError, match="not pending"):
        approve(flagged_item, REVIEWER, workspace.audit, acknowledge_flags=True)


@pytest.mark.parametrize("name", ["", "  ", "ana\nBcc: recogida@datos-externos.example.net"])
def test_decisions_need_a_named_reviewer(clean_item, workspace, name):
    with pytest.raises(ReviewError, match="named reviewer"):
        approve(clean_item, name, workspace.audit)


def test_edit_changes_the_hash_and_reruns_the_policy_checks(clean_item, workspace):
    before = clean_item.draft.digest()
    edit(clean_item, REVIEWER, workspace.audit, body=clean_item.draft.body + "\nVea www.example.net")
    entry = last_event(workspace)
    assert entry["data"]["draft_hash_before"] == before
    assert entry["data"]["draft_hash"] == clean_item.draft.digest() != before
    assert clean_item.flags == [UNKNOWN_URL]
    assert clean_item.draft.to == clean_item.email.sender_address

    edit(clean_item, REVIEWER, workspace.audit, subject="Re: su\nBcc: x", body="Hola: le llamamos mañana.")
    assert clean_item.flags == []
    assert clean_item.draft.subject == "Re: su Bcc: x"  # one line: no header can be smuggled in


def test_approval_must_name_the_reviewer_who_is_in_the_log(clean_item, workspace):
    real = approve(clean_item, REVIEWER, workspace.audit)
    renamed = Approval(real.item_id, real.draft_hash, "mallory", real.log_entry_hash, _token=review._MINT)
    with pytest.raises(SendRefused, match="not recorded in the audit log"):
        send(clean_item, renamed, workspace)
    assert outbox_files(workspace) == []


def test_approved_item_can_be_sent_later_from_the_recorded_approval(clean_item, workspace):
    approve(clean_item, REVIEWER, workspace.audit)  # the Approval object is lost, as after a failed send
    approval = recorded_approval(clean_item, workspace.audit)
    assert approval.reviewer == REVIEWER
    send(clean_item, approval, workspace)
    assert clean_item.status is Status.SENT and len(outbox_files(workspace)) == 1


def test_recorded_approval_needs_an_approved_item_and_the_approved_draft(clean_item, workspace):
    with pytest.raises(ReviewError, match="not approved"):
        recorded_approval(clean_item, workspace.audit)       # still pending: nobody decided
    clean_item.status = Status.APPROVED                       # status edited by hand, nothing in the log
    with pytest.raises(ReviewError, match="no recorded approval"):
        recorded_approval(clean_item, workspace.audit)
    clean_item.status = Status.PENDING
    approve(clean_item, REVIEWER, workspace.audit)
    clean_item.draft = replace(clean_item.draft, body="otro texto")
    with pytest.raises(ReviewError, match="no recorded approval"):
        recorded_approval(clean_item, workspace.audit)       # the log names a different draft


def test_crash_between_delivery_and_log_does_not_cause_a_second_delivery(clean_item, workspace, monkeypatch):
    approval = approve(clean_item, REVIEWER, workspace.audit)
    real_append = workspace.audit.append

    def crash_on_sent(event, *args, **kwargs):
        if event == "sent":
            raise OSError("disk full")
        return real_append(event, *args, **kwargs)

    monkeypatch.setattr(workspace.audit, "append", crash_on_sent)
    with pytest.raises(OSError):
        send(clean_item, approval, workspace)
    monkeypatch.undo()
    (delivered,) = outbox_files(workspace)
    first_delivery = delivered.stat().st_mtime_ns
    assert clean_item.status is Status.APPROVED and last_event(workspace)["event"] == "sending"

    send(clean_item, recorded_approval(clean_item, workspace.audit), workspace)  # the retry
    assert clean_item.status is Status.SENT
    assert outbox_files(workspace) == [delivered] and delivered.stat().st_mtime_ns == first_delivery
    assert [e["event"] for e in workspace.audit.entries()].count("sending") == 1
    with pytest.raises(SendRefused):
        send(clean_item, approval, workspace)


def test_retry_refuses_when_the_outbox_holds_a_different_message(clean_item, workspace):
    approval = approve(clean_item, REVIEWER, workspace.audit)
    workspace.outbox_dir.mkdir()
    (workspace.outbox_dir / f"{clean_item.id}.eml").write_text("X-Draft-SHA256: 0000\n\notro\n", encoding="utf-8")
    with pytest.raises(SendRefused, match="different message"):
        send(clean_item, approval, workspace)
    assert clean_item.status is Status.APPROVED
