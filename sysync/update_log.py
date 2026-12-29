from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path


def default_update_log_path(config_setup_root: Path) -> Path:
    return config_setup_root / '.local/update-log.jsonl'


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class UpdateLogWriter:
    """Durable, append-only record of every package update sysync has attempted --
    'durable' meaning each entry is flushed to disk as soon as that one update finishes
    (success or failure), not batched until the whole run completes, so a crash mid-run
    still leaves an accurate partial history up to the point of the crash.

    Not a rollback mechanism itself (npm/pipx can reinstall an exact prior version
    reliably; brew's old bottles are often pruned upstream; mas has no version-pinning
    at all) -- this is the record that makes manually bisecting "which update broke X"
    possible, and that a future source-scoped rollback command would read from."""

    path: Path

    def append(self, entry: dict[str, object]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(entry) + '\n')

    def read_all(self) -> list[dict[str, object]]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding='utf-8').splitlines()
        return [json.loads(line) for line in lines if line.strip()]
