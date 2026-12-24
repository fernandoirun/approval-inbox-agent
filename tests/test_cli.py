"""Command-line smoke tests. Everything runs offline in a temporary workspace."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from approval_inbox.cli import _printable, main
from approval_inbox.models import Status
from approval_inbox.workspace import Workspace

from conftest import INBOX


@pytest.fixture
def cli(tmp_path, capsys):
    """Run one command against a fresh workspace and return (exit code, stdout, stderr)."""
    root = str(tmp_path / "ws")

    def run(*args: str) -> tuple[int, str, str]:
        code = main(["--workspace", root, *args])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    run.workspace = lambda: Workspace(root)
    return run


def pending_ids(workspace: Workspace, flagged: bool) -> list[str]:
    return [i.id for i in workspace.load().values() if i.status is Status.PENDING and bool(i.flags) == flagged]


def test_demo_runs_offline_and_ends_with_an_intact_log(capsys):
    assert main(["demo", "--inbox", str(INBOX)]) == 0
    out = capsys.readouterr().out
    assert "12 emails read, 11 drafts queued, 1 skipped" in out
    assert out.count("-> refused:") == 3
    assert "9 messages in" in out
    assert "audit log OK" in out


def test_python_dash_m_entry_point():
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root / "src"), "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run(
        [sys.executable, "-m", "approval_inbox", "demo"], cwd=root, env=env, capture_output=True, timeout=120
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert b"audit log OK" in result.stdout


def test_triage_review_outbox_and_verify_log(cli):
    code, out, _ = cli("triage", "--inbox", str(INBOX))
    assert code == 0 and "12 emails read, 12 new items, 0 already in the queue, 0 skipped" in out
    item_id = pending_ids(cli.workspace(), flagged=False)[0]

    code, out, _ = cli("review", "--approve", item_id, "--reviewer", "ana")
    assert code == 0 and "approved by ana and sent (simulated)" in out
    assert cli.workspace().load()[item_id].status is Status.SENT

    code, out, _ = cli("outbox", "--show", item_id)
    assert code == 0 and "1 messages in" in out and "Instalaciones Lumen" in out

    code, out, _ = cli("queue")
    assert code == 0 and out.count("pending") == 10 and out.count("sent") == 1

    code, out, _ = cli("verify-log")
    assert code == 0 and "audit log OK: 15 entries" in out  # 12 triage + approved, sending, sent

    code, out, _ = cli("triage", "--inbox", str(INBOX))
    assert code == 0 and "12 emails read, 0 new items, 12 already in the queue, 0 skipped" in out


def test_flagged_draft_is_not_approved_without_the_acknowledgement_flag(cli):
    cli("triage", "--inbox", str(INBOX))
    item_id = pending_ids(cli.workspace(), flagged=True)[0]

    code, _, err = cli("review", "--approve", item_id, "--reviewer", "ana")
    assert code == 1 and "careful review" in err
    assert cli.workspace().load()[item_id].status is Status.PENDING
    assert not cli.workspace().outbox_dir.exists()

    code, out, _ = cli("review", "--reject", item_id, "--reviewer", "ana", "--reason", "injection")
    assert code == 0 and "rejected by ana" in out
    assert cli.workspace().load()[item_id].status is Status.REJECTED


def test_unknown_item_and_missing_inbox_are_reported_without_a_traceback(cli, tmp_path):
    code, _, err = cli("review", "--approve", "ffffffff")
    assert code == 1 and "no item with id ffffffff" in err
    code, _, err = cli("triage", "--inbox", str(tmp_path / "nowhere"))
    assert code == 1 and "inbox folder not found" in err


def test_verify_log_fails_after_tampering(cli):
    cli("triage", "--inbox", str(INBOX))
    log_path = cli.workspace().audit.path
    log_path.write_text(log_path.read_text(encoding="utf-8").replace("suspected_injection", "none"), encoding="utf-8")
    code, out, _ = cli("verify-log")
    assert code == 1 and "audit log BROKEN" in out


def test_interactive_review_approve_reject_and_confirmation(cli, monkeypatch):
    cli("triage", "--inbox", str(INBOX))
    workspace = cli.workspace()
    first_clean = pending_ids(workspace, flagged=False)[0]
    first_flagged = pending_ids(workspace, flagged=True)[0]
    order = [i.id for i in workspace.load().values() if i.status is Status.PENDING]
    answers = []
    for item_id in order:
        if item_id == first_clean:
            answers.append("a")
        elif item_id == first_flagged:
            answers += ["a", "wrong-id", "r", "looks like an injection"]  # one keystroke is not enough
        else:
            answers.append("s")
    replies = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(replies))

    code, out, _ = cli("review", "--reviewer", "ana")
    assert code == 0 and "NEEDS CAREFUL REVIEW" in out and "not done:" in out
    queue = cli.workspace().load()
    assert queue[first_clean].status is Status.SENT
    assert queue[first_flagged].status is Status.REJECTED
    assert [p.stem for p in cli.workspace().outbox_dir.glob("*.eml")] == [first_clean]


def test_untrusted_text_cannot_send_escape_sequences_to_the_reviewers_terminal():
    assert _printable("factura\x1b[2J\x07 pendiente\n") == "factura?[2J? pendiente\n"


def test_no_command_prints_escape_sequences_from_an_encoded_subject(cli, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    # The header is plain ASCII on the wire; decoding it yields ESC[2J (clear screen).
    (inbox / "01.eml").write_text(
        "From: Eva <eva@example.org>\nMessage-ID: <escape@example.org>\n"
        "Subject: =?utf-8?q?Factura=1b=5b2J_pagada?=\n\nTengo una duda con la factura.\n",
        encoding="utf-8",
    )
    printed = cli("triage", "--inbox", str(inbox))[1]
    (item_id,) = pending_ids(cli.workspace(), flagged=False)
    printed += cli("queue")[1]
    printed += cli("review", "--approve", item_id, "--reviewer", "ana")[1]
    code, outbox, _ = cli("outbox", "--show", item_id)

    assert code == 0 and "Re: Factura?[2J pagada" in outbox
    assert "\x1b" not in printed + outbox


def test_triage_reports_a_malformed_email_and_processes_the_rest(cli, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    for source in sorted(INBOX.glob("*.eml"))[:3]:
        (inbox / source.name).write_bytes(source.read_bytes())
    (inbox / "00-bad.eml").write_text("From: undisclosed-recipients:;\nSubject: hola\n\ntexto\n", encoding="utf-8")

    code, out, _ = cli("triage", "--inbox", str(inbox))
    assert code == 0 and "3 emails read, 3 new items, 0 already in the queue, 1 skipped" in out
    assert "skipped 00-bad.eml: unreadable" in out
    assert cli.workspace().audit.entries()[0]["event"] == "unreadable_email"
    assert len(cli.workspace().load()) == 3


def test_failed_send_leaves_the_item_approved_and_send_command_finishes_it(cli):
    cli("triage", "--inbox", str(INBOX))
    workspace = cli.workspace()
    item_id = pending_ids(workspace, flagged=False)[0]
    workspace.outbox_dir.write_text("in the way", encoding="utf-8")  # the outbox folder cannot be created

    code, _, err = cli("review", "--approve", item_id, "--reviewer", "ana")
    assert code == 1 and f"retry with: approval-inbox send {item_id}" in err
    assert cli.workspace().load()[item_id].status is Status.APPROVED

    workspace.outbox_dir.unlink()
    code, out, _ = cli("send", item_id)
    assert code == 0 and "sent (simulated)" in out
    assert cli.workspace().load()[item_id].status is Status.SENT
    message = (workspace.outbox_dir / f"{item_id}.eml").read_text(encoding="utf-8")
    assert "X-Approved-By: ana" in message

    code, _, err = cli("send", item_id)  # nothing left to send
    assert code == 1 and "not approved" in err
