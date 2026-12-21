"""Append-only audit log: one JSON object per line, chained by SHA-256.

Each entry stores the hash of the previous one, so editing, removing or
reordering a line breaks the chain from that point on. What a hash chain
cannot show on its own is a truncated tail, or a file rewritten from scratch by
someone able to recompute every hash; for that the head hash printed by
``verify-log`` has to be stored somewhere the writer cannot reach.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

GENESIS = "0" * 64


class AuditError(RuntimeError):
    """The log cannot be read, so nothing may be appended to it."""


def entry_hash(entry: dict) -> str:
    body = {key: value for key, value in entry.items() if key != "hash"}
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def _lines(self) -> list[str]:
        if not self.path.exists():
            return []
        # Split on "\n" only: str.splitlines() would also break on U+2028, U+0085 and others.
        return [line for line in self.path.read_text(encoding="utf-8").split("\n") if line.strip()]

    def entries(self) -> list[dict]:
        try:
            return [json.loads(line) for line in self._lines()]
        except json.JSONDecodeError as exc:
            raise AuditError(f"audit log is not readable: {exc}") from exc

    def append(self, event: str, actor: str, item_id: str | None = None, **data: object) -> dict:
        """Add one entry and return it. Who (actor), what (event, data), when (ts)."""
        entries = self.entries()
        entry = {
            "seq": len(entries),
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "actor": actor,
            "event": event,
            "item_id": item_id,
            "data": data,
            "prev_hash": entries[-1]["hash"] if entries else GENESIS,
        }
        entry["hash"] = entry_hash(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            # ASCII on disk, so no character in logged text can act as a line break.
            handle.write(json.dumps(entry, sort_keys=True, ensure_ascii=True) + "\n")
        return entry

    def verify(self) -> list[str]:
        """Return the problems found in the chain; an empty list means it holds."""
        problems = []
        previous = GENESIS
        for number, line in enumerate(self._lines()):
            try:
                entry = json.loads(line)
                stored = entry["hash"]
            except (json.JSONDecodeError, KeyError, TypeError):
                problems.append(f"line {number + 1}: not a valid log entry")
                continue
            if entry.get("seq") != number:
                problems.append(f"line {number + 1}: sequence number is {entry.get('seq')}, expected {number}")
            if entry.get("prev_hash") != previous:
                problems.append(f"line {number + 1}: does not link to the previous entry")
            if entry_hash(entry) != stored:
                problems.append(f"line {number + 1}: content does not match its hash")
            previous = stored
        return problems
