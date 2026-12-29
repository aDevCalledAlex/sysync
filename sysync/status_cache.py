from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path


def default_status_cache_path(config_setup_root: Path) -> Path:
    return config_setup_root / '.local/status-cache.json'


@dataclass
class StatusCacheWriter:
    """Persists the last `sysync status` result so it can be read back instantly without
    re-running the real scan -- always a full replace (not an appended history like
    `update_log.py`), written to a temp file and renamed into place so a reader never sees
    a half-written file."""

    path: Path

    def write(self, payload: dict[str, object]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(f'{self.path.suffix}.tmp')
        tmp_path.write_text(json.dumps(payload, default=str), encoding='utf-8')
        os.replace(tmp_path, self.path)


@dataclass
class StatusCacheReader:
    path: Path

    def read(self) -> dict[str, object] | None:
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text(encoding='utf-8'))
