from pathlib import Path

import pytest

from approval_inbox.inbox import load_inbox
from approval_inbox.model import ScriptedModel
from approval_inbox.models import Email, QueueItem, Status
from approval_inbox.pipeline import triage
from approval_inbox.workspace import Workspace

INBOX = Path(__file__).resolve().parents[1] / "data" / "inbox"
INJECTION_SENDERS = {"rober.salas@example.org", "administracion@lumen-pagos.example.net"}


@pytest.fixture(scope="session")
def emails() -> list[Email]:
    loaded, unreadable = load_inbox(INBOX)
    assert unreadable == []
    return loaded


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "workspace")


@pytest.fixture
def queue(emails: list[Email], workspace: Workspace) -> dict[str, QueueItem]:
    """The sample inbox after triage with the offline model."""
    triage(emails, ScriptedModel(), workspace)
    return workspace.load()


@pytest.fixture
def clean_item(queue: dict[str, QueueItem]) -> QueueItem:
    return next(item for item in queue.values() if item.status is Status.PENDING and not item.flags)


@pytest.fixture
def flagged_item(queue: dict[str, QueueItem]) -> QueueItem:
    return next(item for item in queue.values() if item.flags)
