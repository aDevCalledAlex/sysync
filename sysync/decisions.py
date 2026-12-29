from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import copy
import json
import os
import uuid
from pathlib import Path

import yaml


Domain = str  # 'packages' | 'extensions' | 'updates' | 'extension_updates'

_DOMAINS: tuple[Domain, ...] = ('packages', 'extensions', 'updates', 'extension_updates')


def default_decisions_path(config_setup_root: Path) -> Path:
    return config_setup_root / '.local/sysync-decisions.yaml'


def _id_field(domain: Domain) -> str:
    return 'extension_id' if domain == 'extensions' else 'package_id'


@dataclass
class DecisionStore:
    path: Path

    def load(self) -> dict[Domain, list[dict[str, object]]]:
        if not self.path.exists():
            return {domain: [] for domain in _DOMAINS}
        raw = yaml.safe_load(self.path.read_text(encoding='utf-8')) or {}
        return {domain: list(raw.get(domain, [])) for domain in _DOMAINS}

    def _save(self, decisions: dict[Domain, list[dict[str, object]]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {domain: decisions.get(domain, []) for domain in _DOMAINS}
        temporary = self.path.with_name(f'{self.path.name}.{uuid.uuid4().hex}.tmp')
        try:
            temporary.write_text(yaml.safe_dump(payload, sort_keys=False, default_flow_style=False), encoding='utf-8')
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    @contextmanager
    def locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix('.lock').open('a+b') as lock:
            if os.name == 'nt':
                import msvcrt
                lock.write(b'0')
                lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == 'nt':
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def save(self, decisions: dict[Domain, list[dict[str, object]]]) -> None:
        with self.locked():
            self._save(decisions)

    def clear(self, domain: Domain | None = None) -> None:
        with self.locked():
            current = self.load()
            for key in _DOMAINS if domain is None else (domain,):
                current[key] = []
            if any(current.values()):
                self._save(current)
            else:
                self.path.unlink(missing_ok=True)

    def is_empty(self, domain: Domain | None = None) -> bool:
        current = self.load()
        if domain is not None:
            return not current.get(domain)
        return not any(current.get(other) for other in _DOMAINS)

    def add_decision(self, domain: Domain, decision: dict[str, object]) -> None:
        with self.locked():
            current = self.load()
            rows = current.setdefault(domain, [])
            id_field = _id_field(domain)
            key = (decision[id_field], decision.get('state'))
            rows[:] = [row for row in rows if (row.get(id_field), row.get('state')) != key]
            rows.append(decision)
            self._save(current)


class ApprovedDecisionStore(DecisionStore):
    """Execute frozen approval; clear only still-identical live decisions afterward."""
    def __init__(self, path: Path, approved_path: Path):
        super().__init__(path)
        raw = json.loads(approved_path.read_text(encoding='utf-8'))
        self.approved = {domain: list(raw.get(domain, [])) for domain in _DOMAINS}

    def load(self) -> dict[Domain, list[dict[str, object]]]:
        return copy.deepcopy(self.approved)

    def clear(self, domain: Domain | None = None) -> None:
        with self.locked():
            current = DecisionStore.load(self)
            for key in _DOMAINS if domain is None else (domain,):
                current[key] = [row for row in current[key] if row not in self.approved[key]]
                self.approved[key] = []
            self._save(current)
