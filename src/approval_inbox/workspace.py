"""Where the agent keeps its state: ``queue.json``, ``audit.jsonl`` and ``outbox/``."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .audit import AuditLog
from .models import QueueItem


class Workspace:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.queue_path = self.root / "queue.json"
        self.outbox_dir = self.root / "outbox"
        self.audit = AuditLog(self.root / "audit.jsonl")

    def load(self) -> dict[str, QueueItem]:
        if not self.queue_path.exists():
            return {}
        data = json.loads(self.queue_path.read_text(encoding="utf-8"))
        return {entry["id"]: QueueItem.from_dict(entry) for entry in data}

    def save(self, queue: dict[str, QueueItem]) -> None:
        payload = json.dumps([item.to_dict() for item in queue.values()], ensure_ascii=False, indent=2)
        temporary = self.queue_path.with_suffix(".tmp")
        temporary.write_text(payload, encoding="utf-8")
        os.replace(temporary, self.queue_path)  # never leave a half-written queue
