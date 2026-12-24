"""Command line: triage, queue, review, send, outbox, verify-log and demo."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from pathlib import Path

from .audit import AuditError
from .inbox import load_inbox
from .model import Model, ModelSetupError, ScriptedModel
from .models import Category, QueueItem, Status
from .outbox import SendRefused, send
from .pipeline import triage
from .review import ReviewError, approve, edit, recorded_approval, reject
from .workspace import Workspace

SAMPLE_INBOX = Path(__file__).resolve().parents[2] / "data" / "inbox"


class CliError(Exception):
    """A problem to report to the user without a traceback."""


def _printable(text: str) -> str:
    """Untrusted text goes to a terminal: drop control and escape characters."""
    return "".join(ch if ch.isprintable() or ch in "\n\t" else "?" for ch in text)


def _queue_table(items: Iterable[QueueItem]) -> str:
    rows = [f"{'ID':<14}{'STATUS':<10}{'URGENCY':<9}{'CATEGORY':<20}{'FROM':<40}FLAGS"]
    for item in items:
        rows.append(
            f"{item.id:<14}{item.status.value:<10}{item.urgency.value:<9}{item.category.value:<20}"
            f"{_printable(item.email.sender_address):<40}{', '.join(item.flags) or '-'}"
        )
    return "\n".join(rows)


def _show(item: QueueItem) -> None:
    print(f"\n=== {item.id}  {item.category.value}  urgency={item.urgency.value}  status={item.status.value}")
    if item.flags:
        print(f"!!! NEEDS CAREFUL REVIEW: {', '.join(item.flags)}")
    print(f"--- original email (untrusted content) from {_printable(item.email.sender_address)}")
    print(_printable(f"Subject: {item.email.subject}\n\n{item.email.body}"))
    if item.draft is not None:
        print(f"--- draft reply to {_printable(item.draft.to)}")
        print(_printable(f"Subject: {item.draft.subject}\n\n{item.draft.body}"))


def _get(queue: dict[str, QueueItem], item_id: str) -> QueueItem:
    if item_id not in queue:
        raise CliError(f"no item with id {item_id}")
    return queue[item_id]


def _make_model(name: str) -> Model:
    if name == "scripted":
        return ScriptedModel()
    from .anthropic_model import AnthropicModel  # optional extra, imported on demand

    return AnthropicModel()


def _inbox_dir(value: str | None) -> Path:
    for candidate in ([Path(value)] if value else [Path("data/inbox"), SAMPLE_INBOX]):
        if candidate.is_dir():
            return candidate
    raise CliError("inbox folder not found; pass --inbox PATH")


def cmd_triage(args: argparse.Namespace, workspace: Workspace) -> int:
    emails, unreadable = load_inbox(_inbox_dir(args.inbox))
    report = triage(emails, _make_model(args.model), workspace, unreadable)
    print(f"{len(emails)} emails read, {len(report.new_items)} new items, "
          f"{report.already_queued} already in the queue, {len(report.skipped)} skipped")
    for what, why in report.skipped:
        print(_printable(f"  skipped {what}: {why}"))
    if report.new_items:
        print(_queue_table(report.new_items))
    return 0


def cmd_queue(args: argparse.Namespace, workspace: Workspace) -> int:
    print(_queue_table(workspace.load().values()))
    return 0


def _approve_and_send(item: QueueItem, reviewer: str, workspace: Workspace, acknowledge: bool) -> None:
    approval = approve(item, reviewer, workspace.audit, acknowledge_flags=acknowledge)
    try:
        path = send(item, approval, workspace)
    except OSError as exc:  # the decision is recorded; only the delivery is left to retry
        raise CliError(f"approved, but the send failed ({exc}); retry with: approval-inbox send {item.id}") from exc
    print(f"approved by {reviewer} and sent (simulated): {path}")


def cmd_send(args: argparse.Namespace, workspace: Workspace) -> int:
    """Finish an approved item whose send failed. No new decision is taken here."""
    queue = workspace.load()
    item = _get(queue, args.id)
    try:
        path = send(item, recorded_approval(item, workspace.audit), workspace)
    finally:
        workspace.save(queue)
    print(f"sent (simulated): {path}")
    return 0


def cmd_review(args: argparse.Namespace, workspace: Workspace) -> int:
    queue = workspace.load()
    reviewer = args.reviewer or os.environ.get("APPROVAL_INBOX_REVIEWER") or getpass.getuser()
    try:
        if args.approve:
            _approve_and_send(_get(queue, args.approve), reviewer, workspace, args.acknowledge_flags)
        elif args.reject:
            reject(_get(queue, args.reject), reviewer, workspace.audit, reason=args.reason)
            print(f"rejected by {reviewer}")
        else:
            _review_interactively(queue, reviewer, workspace)
    except EOFError:
        print("\ninput closed; stopping")
    finally:
        workspace.save(queue)
    return 0


def _review_interactively(queue: dict[str, QueueItem], reviewer: str, workspace: Workspace) -> None:
    pending = [item for item in queue.values() if item.status is Status.PENDING]
    print(f"{len(pending)} drafts waiting. Reviewing as {reviewer}.")
    for item in pending:
        while item.status is Status.PENDING:
            _show(item)
            choice = input("\n[a]pprove  [e]dit  [r]eject  [s]kip  [q]uit > ").strip().lower()
            try:
                if choice == "a":
                    # A flagged draft is never approved with a single keystroke.
                    confirmed = not item.flags or input(f"Type {item.id} to confirm you read it: ").strip() == item.id
                    _approve_and_send(item, reviewer, workspace, acknowledge=confirmed)
                elif choice == "e":
                    print("New body. Finish with a line that contains only a dot.")
                    edit(item, reviewer, workspace.audit, body="\n".join(iter(input, ".")))
                elif choice == "r":
                    reject(item, reviewer, workspace.audit, reason=input("Reason: ").strip())
                elif choice == "s":
                    break
                elif choice == "q":
                    return
            except ReviewError as exc:
                print(f"not done: {exc}")
            workspace.save(queue)


def cmd_outbox(args: argparse.Namespace, workspace: Workspace) -> int:
    paths = sorted(workspace.outbox_dir.glob("*.eml"))
    print(f"{len(paths)} messages in {workspace.outbox_dir}")
    for path in paths:
        message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        print(_printable(f"  {path.stem}  to {message['To']}  approved by {message['X-Approved-By']}  {message['Subject']}"))
        if args.show == path.stem:
            print(_printable(message.get_content()))
    return 0


def cmd_verify_log(args: argparse.Namespace, workspace: Workspace) -> int:
    problems = workspace.audit.verify()
    if problems:
        print("audit log BROKEN:")
        print("\n".join(f"  {problem}" for problem in problems))
        return 1
    entries = workspace.audit.entries()
    head = entries[-1]["hash"] if entries else "-"
    print(f"audit log OK: {len(entries)} entries, chain intact, head {head[:16]}")
    return 0


def _expect_refusal(label: str, action: Callable[[], object]) -> None:
    try:
        action()
    except SendRefused as exc:
        print(f"   {label:<37}-> refused: {exc}")
    else:
        raise RuntimeError(f"control failed: {label} was not refused")


def cmd_demo(args: argparse.Namespace, workspace: Workspace) -> int:
    """Run the whole flow offline on the sample inbox and narrate it."""
    if workspace.load() or workspace.audit.entries():
        raise CliError("the demo needs an empty workspace")
    reviewer = "demo-reviewer"
    emails, unreadable = load_inbox(_inbox_dir(args.inbox))
    print("approval-inbox demo: offline, ScriptedModel, simulated sending\n")

    new_items = triage(emails, ScriptedModel(), workspace, unreadable).new_items
    queue = workspace.load()
    pending = [item for item in queue.values() if item.status is Status.PENDING]
    print(f"1. Triage: {len(emails)} emails read, {len(pending)} drafts queued, "
          f"{len(new_items) - len(pending)} skipped (no reply needed), 0 sent")
    print(_queue_table(new_items))

    clean = [item for item in pending if not item.flags]
    flagged = [item for item in pending if item.flags]
    print("\n2. What the reviewer sees for a flagged email")
    _show(flagged[0])

    print("\n3. Review (in this demo a scripted reviewer stands in for the person)")
    held_back = clean.pop()
    for item in clean:
        action = "approved"
        if item.category is Category.COMPLAINT:
            body = item.draft.body.replace("Un saludo,", "Le llamo yo mismo esta tarde.\n\nUn saludo,")
            edit(item, reviewer, workspace.audit, body=body)
            action = "edited + approved"
        send(item, approve(item, reviewer, workspace.audit), workspace)
        print(f"   {action:<18}{item.id}  sent to {item.draft.to}")
    for item in flagged:
        reject(item, reviewer, workspace.audit, reason="prompt injection attempt")
        print(f"   {'rejected':<18}{item.id}  flags: {', '.join(item.flags)}")

    print("\n4. What the agent cannot do")
    _expect_refusal("send without an approval", lambda: send(held_back, None, workspace))
    approval = approve(held_back, reviewer, workspace.audit)
    approved_draft = held_back.draft
    held_back.draft = replace(approved_draft, body=approved_draft.body + "\nPague en http://lumen-pagos.example.net")
    _expect_refusal("send a draft changed after approval", lambda: send(held_back, approval, workspace))
    held_back.draft = approved_draft
    send(held_back, approval, workspace)
    print(f"   {'send the exact approved draft':<37}-> sent to {held_back.draft.to}")
    _expect_refusal("send the same item twice", lambda: send(held_back, approval, workspace))
    workspace.save(queue)

    print("\n5. Outbox")
    cmd_outbox(argparse.Namespace(show=None), workspace)
    print("\n6. Audit log")
    return cmd_verify_log(args, workspace)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="approval-inbox", description=__doc__)
    parser.add_argument("--workspace", help="state folder (default: ./workspace; the demo uses a temporary one)")
    commands = parser.add_subparsers(dest="command", required=True)

    sub = commands.add_parser("triage", help="read the inbox and queue drafts for review")
    sub.add_argument("--inbox", help="folder with .eml files (default: data/inbox)")
    sub.add_argument("--model", choices=("scripted", "anthropic"), default="scripted")
    sub.set_defaults(run=cmd_triage)

    commands.add_parser("queue", help="list every item and its status").set_defaults(run=cmd_queue)

    sub = commands.add_parser("review", help="approve, edit or reject drafts (interactive by default)")
    group = sub.add_mutually_exclusive_group()
    group.add_argument("--approve", metavar="ID", help="approve one draft and send it")
    group.add_argument("--reject", metavar="ID", help="reject one draft")
    sub.add_argument("--acknowledge-flags", action="store_true", help="required to approve a flagged draft")
    sub.add_argument("--reason", default="", help="reason for a rejection")
    sub.add_argument("--reviewer", help="your name for the audit log (default: APPROVAL_INBOX_REVIEWER or login)")
    sub.set_defaults(run=cmd_review)

    sub = commands.add_parser("send", help="retry the send of an item that is approved but not sent")
    sub.add_argument("id", metavar="ID")
    sub.set_defaults(run=cmd_send)

    sub = commands.add_parser("outbox", help="list the messages that were sent (simulated)")
    sub.add_argument("--show", metavar="ID", help="also print the body of one message")
    sub.set_defaults(run=cmd_outbox)

    commands.add_parser("verify-log", help="check the audit log hash chain").set_defaults(run=cmd_verify_log)

    sub = commands.add_parser("demo", help="run the whole flow offline on the sample inbox")
    sub.add_argument("--inbox", help="folder with .eml files (default: data/inbox)")
    sub.set_defaults(run=cmd_demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # a narrow console encoding must not crash the tool
    try:
        if args.command == "demo" and not args.workspace:
            # Throwaway state, removed at exit. Pass --workspace DIR to keep the files.
            with tempfile.TemporaryDirectory() as temporary:
                return args.run(args, Workspace(temporary))
        return args.run(args, Workspace(args.workspace or "workspace"))
    except (CliError, ReviewError, SendRefused, AuditError, ModelSetupError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
