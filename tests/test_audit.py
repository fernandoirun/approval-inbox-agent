"""The audit log hash chain detects edits, removals, reordering and forged entries."""

import json

import pytest

from approval_inbox.audit import GENESIS, AuditError, AuditLog, entry_hash


@pytest.fixture
def log(tmp_path) -> AuditLog:
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append("queued", actor="agent", item_id="aaaa0001", category="quote_request")
    log.append("approved", actor="ana", item_id="aaaa0001", draft_hash="abc")
    log.append("sent", actor="system", item_id="aaaa0001", to="marta.ibarra@example.com")
    return log


def rewrite(log: AuditLog, lines: list[str]) -> None:
    log.path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def read(log: AuditLog) -> list[str]:
    return log.path.read_text(encoding="utf-8").splitlines()


def test_missing_log_is_an_empty_valid_chain(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    assert log.entries() == [] and log.verify() == []


def test_entries_are_chained_from_genesis(log):
    first, second, third = log.entries()
    assert first["prev_hash"] == GENESIS
    assert (second["prev_hash"], third["prev_hash"]) == (first["hash"], second["hash"])
    assert [entry["seq"] for entry in (first, second, third)] == [0, 1, 2]
    assert log.verify() == []


def test_append_only_adds_lines(log):
    before = read(log)
    log.append("rejected", actor="ana", item_id="aaaa0002")
    assert read(log)[:3] == before


def test_editing_an_entry_is_detected(log):
    lines = read(log)
    lines[1] = lines[1].replace("ana", "someone-else")
    rewrite(log, lines)
    assert log.verify() == ["line 2: content does not match its hash"]


def test_editing_an_entry_and_recomputing_its_hash_breaks_the_next_link(log):
    lines = read(log)
    entry = json.loads(lines[1])
    entry["data"]["draft_hash"] = "forged"
    entry["hash"] = entry_hash(entry)
    lines[1] = json.dumps(entry, sort_keys=True)
    rewrite(log, lines)
    assert log.verify() == ["line 3: does not link to the previous entry"]


def test_removing_an_entry_is_detected(log):
    lines = read(log)
    rewrite(log, [lines[0], lines[2]])
    assert any("does not link" in problem for problem in log.verify())


def test_reordering_entries_is_detected(log):
    lines = read(log)
    rewrite(log, [lines[1], lines[0], lines[2]])
    assert log.verify() != []


def test_forged_entry_appended_by_hand_is_detected(log):
    forged = {"seq": 3, "ts": "2026-11-13T10:00:00+00:00", "actor": "ana", "event": "approved",
              "item_id": "bbbb0002", "data": {}, "prev_hash": GENESIS}
    forged["hash"] = entry_hash(forged)
    rewrite(log, [*read(log), json.dumps(forged)])
    assert log.verify() == ["line 4: does not link to the previous entry"]


def test_nothing_is_appended_to_an_unreadable_log(log):
    rewrite(log, [*read(log), "not json"])
    assert log.verify() == ["line 4: not a valid log entry"]
    with pytest.raises(AuditError):
        log.append("queued", actor="agent")


def test_unicode_line_separators_in_logged_text_do_not_break_the_log(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    reason = "primera\u2028segunda\u0085tercera\x1c\x1d\x1e fin \u00f1"
    log.append("rejected", actor="ana", item_id="aaaa0001", reason=reason)
    log.append("queued", actor="agent", item_id="aaaa0002")  # the next append must still work
    assert log.verify() == []
    assert log.path.read_text(encoding="utf-8").count("\n") == 2
    assert log.entries()[0]["data"]["reason"] == reason
