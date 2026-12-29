from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import traceback
import uuid
from typing import Any

from sysync.update_log import now_iso


def default_journal_path(config_setup_root: Path) -> Path:
    return config_setup_root / '.local/journal.jsonl'


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class JournalWriter:
    """Append-only record of detect/decide/apply events. Each line is flushed as soon as
    the event happens, so a crash mid-run still leaves an accurate partial history.

    This is the source of truth for "what did sysync just do and why." `update-log.jsonl`
    stays as the updates-only bisect view; apply/decide now write here too."""

    path: Path

    def append(self, event: dict[str, object]) -> None:
        payload = dict(event)
        payload.setdefault('ts', now_iso())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(payload, default=str) + '\n')

    def append_error(
        self,
        *,
        kind: str,
        source: str,
        message: str,
        stack: str | None = None,
        run_id: str | None = None,
        extra: dict[str, object] | None = None,
    ) -> None:
        payload: dict[str, object] = {
            'event': 'error',
            'kind': kind,
            'source': source,
            'message': message,
        }
        if stack:
            payload['stack'] = stack
        if run_id is not None:
            payload['run_id'] = run_id
        if extra:
            payload.update(extra)
        self.append(payload)

    def append_exception(
        self,
        exc: BaseException,
        *,
        kind: str,
        source: str,
        run_id: str | None = None,
        extra: dict[str, object] | None = None,
    ) -> None:
        self.append_error(
            kind=kind,
            source=source,
            message=f'{type(exc).__name__}: {exc}',
            stack=''.join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
            run_id=run_id,
            extra=extra,
        )

    def read_all(self) -> list[dict[str, object]]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding='utf-8').splitlines()
        return [json.loads(line) for line in lines if line.strip()]


@dataclass
class JournalingUpdateLogWriter:
    """Dual-write: keep the existing updates-log shape and also emit journal action events
    with the same run_id, so `sysync runs` and `sysync updates-log` agree."""

    inner: Any
    journal: JournalWriter
    kind: str = 'apply-updates'

    def append(self, entry: dict[str, object]) -> None:
        if self.inner is not None:
            self.inner.append(entry)
        event: dict[str, object] = {
            'run_id': entry.get('run_id'),
            'event': 'action_finished',
            'kind': self.kind,
            'domain': 'extensions' if entry.get('source') == 'extension' else 'updates',
            'item_id': entry.get('package_id'),
            'action': 'update',
            'outcome': entry.get('outcome'),
        }
        for key in ('error', 'source', 'channel', 'from_version', 'to_version', 'app_id'):
            if entry.get(key) is not None:
                event[key] = entry[key]
        self.journal.append(event)


def project_runs(events: list[dict[str, object]], *, kind: str | None = None) -> list[dict[str, object]]:
    runs: dict[str, dict[str, object]] = {}
    order: list[str] = []
    for event in events:
        run_id = event.get('run_id')
        if not isinstance(run_id, str) or not run_id:
            continue
        event_kind = event.get('kind')
        if run_id not in runs:
            runs[run_id] = {
                'run_id': run_id,
                'kind': event_kind,
                'started_at': None,
                'finished_at': None,
                'exit_code': None,
                'phases': [],
                'actions': [],
            }
            order.append(run_id)
        run = runs[run_id]
        name = event.get('event')
        if name == 'run_started':
            run['started_at'] = event.get('ts')
            if event_kind is not None:
                run['kind'] = event_kind
        elif name == 'run_finished':
            run['finished_at'] = event.get('ts')
            run['exit_code'] = event.get('exit_code')
        elif name == 'phase' and event.get('name') is not None:
            phases = run['phases']
            assert isinstance(phases, list)
            phases.append(event.get('name'))
        elif name == 'action_started':
            actions = run['actions']
            assert isinstance(actions, list)
            actions.append(_action_from_event(event, outcome='started'))
        elif name == 'action_finished':
            actions = run['actions']
            assert isinstance(actions, list)
            updated = _update_matching_action(actions, event)
            if not updated:
                actions.append(_action_from_event(event, outcome=event.get('outcome')))
    projected = [runs[run_id] for run_id in order]
    if kind is not None:
        return [run for run in projected if run.get('kind') == kind]
    return projected


def last_run(events: list[dict[str, object]], *, kind: str | None = None) -> dict[str, object] | None:
    runs = project_runs(events, kind=kind)
    return runs[-1] if runs else None


def recent_errors(events: list[dict[str, object]], *, limit: int = 20) -> list[dict[str, object]]:
    errors = [event for event in events if event.get('event') == 'error']
    return errors[-limit:]


def project_summary(
    *,
    cache: dict[str, object] | None,
    decisions: dict[str, object],
    events: list[dict[str, object]],
    updates_view: dict[str, object] | None = None,
    packages_view: dict[str, object] | None = None,
) -> dict[str, object]:
    """Exception report: only drift, staged decisions, last journaled run, and the latest
    screen snapshots (updates + packages) when they have been written."""
    domain_statuses = cache.get('domain_statuses', {}) if cache else {}
    if not isinstance(domain_statuses, dict):
        domain_statuses = {}
    packages = domain_statuses.get('packages') if isinstance(domain_statuses.get('packages'), dict) else {}
    configure = domain_statuses.get('configure') if isinstance(domain_statuses.get('configure'), dict) else {}
    extensions = domain_statuses.get('extensions') if isinstance(domain_statuses.get('extensions'), dict) else {}
    return {
        'cached_at': cache.get('generated_at') if cache else None,
        'packages': _package_exceptions(packages),
        'configure': _configure_exceptions(configure),
        'extensions': _extension_exceptions(extensions),
        'decisions': decisions,
        'updates_view': updates_view,
        'packages_view': packages_view,
        'last_run': last_run(events),
        'recent_errors': recent_errors(events),
    }


def _action_from_event(event: dict[str, object], *, outcome: object) -> dict[str, object]:
    action: dict[str, object] = {
        'item_id': event.get('item_id'),
        'action': event.get('action'),
        'domain': event.get('domain'),
        'outcome': outcome,
    }
    for key in ('error', 'source', 'channel', 'path', 'from_version', 'to_version'):
        if event.get(key) is not None:
            action[key] = event[key]
    return action


def _update_matching_action(actions: list[object], event: dict[str, object]) -> bool:
    item_id = event.get('item_id')
    action_name = event.get('action')
    for action in reversed(actions):
        if not isinstance(action, dict):
            continue
        if action.get('item_id') == item_id and action.get('action') == action_name and action.get('outcome') == 'started':
            action['outcome'] = event.get('outcome')
            if event.get('error') is not None:
                action['error'] = event['error']
            for key in ('from_version', 'to_version'):
                if event.get(key) is not None:
                    action[key] = event[key]
            return True
    return False


def _package_exceptions(packages: dict[str, object]) -> dict[str, object]:
    report = packages.get('report') if isinstance(packages.get('report'), dict) else {}
    summary = report.get('summary') if isinstance(report.get('summary'), dict) else {}
    candidates = packages.get('undeclared_candidates')
    if not isinstance(candidates, list):
        items = report.get('items') if isinstance(report.get('items'), list) else []
        candidates = [item for item in items if isinstance(item, dict) and item.get('state') != 'correct']
    return {
        'has_drift': bool(packages.get('has_drift')),
        'counts': summary,
        'items': candidates,
    }


def _configure_exceptions(configure: dict[str, object]) -> dict[str, object]:
    tasks = configure.get('tasks') if isinstance(configure.get('tasks'), list) else []
    needs_run = [task for task in tasks if isinstance(task, dict) and task.get('needs_run')]
    return {
        'has_drift': bool(configure.get('has_drift')),
        'needs_run': needs_run,
    }


def _extension_exceptions(extensions: dict[str, object]) -> dict[str, object]:
    summary = extensions.get('summary') if isinstance(extensions.get('summary'), dict) else {}
    items = extensions.get('items') if isinstance(extensions.get('items'), list) else []
    drifted = [
        item
        for item in items
        if isinstance(item, dict) and item.get('state') not in {'correct', 'preinstalled'}
    ]
    return {
        'has_drift': bool(extensions.get('has_drift')),
        'counts': summary,
        'items': drifted,
    }
