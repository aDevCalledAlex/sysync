from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any

from sysync.update_log import now_iso


def default_updates_view_path(config_setup_root: Path) -> Path:
    return config_setup_root / '.local/latest-updates-view.json'


def default_packages_view_path(config_setup_root: Path) -> Path:
    return config_setup_root / '.local/latest-packages-view.json'


def default_extensions_view_path(config_setup_root: Path) -> Path:
    return config_setup_root / '.local/latest-extensions-view.json'


def default_extension_updates_view_path(config_setup_root: Path) -> Path:
    return config_setup_root / '.local/latest-extension-updates-view.json'


@dataclass
class ViewSnapshotWriter:
    """Atomic replace of the latest UI-shaped snapshot for one screen -- same payload the
    browser just rendered (or is about to render), so an agent can read it without
    recomputing brew/mas/npm/pipx. Not append-only; the journal still records that a
    snapshot was written."""

    path: Path

    def write(self, payload: dict[str, object]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(f'{self.path.suffix}.tmp')
        tmp_path.write_text(json.dumps(payload, default=str), encoding='utf-8')
        os.replace(tmp_path, self.path)


@dataclass
class ViewSnapshotReader:
    path: Path

    def read(self) -> dict[str, object] | None:
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text(encoding='utf-8'))


def build_updates_view_items(
    candidates: list[dict[str, object]],
    update_decisions: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Same action rules the /updates UI uses: current packages can only be skipped,
    outdated packages default to `update`, and manual updates require an explicit opt-in."""
    by_id = {
        str(row['package_id']): str(row['action'])
        for row in update_decisions
        if isinstance(row.get('package_id'), str) and isinstance(row.get('action'), str)
    }
    items: list[dict[str, object]] = []
    for candidate in candidates:
        package_id = str(candidate.get('package_id', ''))
        if not package_id:
            continue
        is_outdated = candidate.get('current_version') != candidate.get('latest_version')
        if not is_outdated:
            # An update decision may have been staged when an earlier inventory was stale.
            # The latest inventory is authoritative: never present an impossible action.
            action = 'skip'
        elif package_id in by_id:
            action = by_id[package_id]
        elif candidate.get('requires_manual_update'):
            action = 'skip'
        else:
            action = 'update'
        items.append({**candidate, 'action': action})
    return items


def build_packages_view_items(
    candidates: list[dict[str, object]],
    package_decisions: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Same action defaults the /resolve/packages UI uses: skip until explicitly staged.
    Match decisions on (package_id, state) like the UI does."""
    by_key: dict[tuple[str, str], dict[str, object]] = {}
    for row in package_decisions:
        package_id = row.get('package_id')
        state = row.get('state')
        action = row.get('action')
        if isinstance(package_id, str) and isinstance(state, str) and isinstance(action, str):
            by_key[(package_id, state)] = row
    items: list[dict[str, object]] = []
    for candidate in candidates:
        package_id = str(candidate.get('package_id', ''))
        state = str(candidate.get('state', ''))
        if not package_id:
            continue
        match = by_key.get((package_id, state))
        if match is not None:
            row = {**candidate, 'action': str(match['action'])}
            owner_id = match.get('owner_id')
            if isinstance(owner_id, str) and owner_id:
                row['owner_id'] = owner_id
            items.append(row)
        else:
            items.append({**candidate, 'action': 'skip'})
    return items


def write_updates_view(
    *,
    path: Path,
    candidates: list[dict[str, object]],
    update_decisions: list[dict[str, object]],
    source: str,
    profile: str | None = None,
    journal: Any | None = None,
) -> dict[str, object]:
    items = build_updates_view_items(candidates, update_decisions)
    payload: dict[str, object] = {
        'generated_at': now_iso(),
        'domain': 'updates',
        'source': source,
        'items': items,
    }
    if profile is not None:
        payload['profile'] = profile
    ViewSnapshotWriter(path=path).write(payload)
    if journal is not None:
        journal.append(
            {
                'event': 'snapshot_written',
                'kind': 'updates',
                'source': source,
                'count': len(items),
            }
        )
    return payload


def write_packages_view(
    *,
    path: Path,
    candidates: list[dict[str, object]],
    package_decisions: list[dict[str, object]],
    source: str,
    profile: str | None = None,
    known_ids: list[str] | None = None,
    journal: Any | None = None,
) -> dict[str, object]:
    items = build_packages_view_items(candidates, package_decisions)
    payload: dict[str, object] = {
        'generated_at': now_iso(),
        'domain': 'packages',
        'source': source,
        'items': items,
        'known_ids': list(known_ids or []),
    }
    if profile is not None:
        payload['profile'] = profile
    ViewSnapshotWriter(path=path).write(payload)
    if journal is not None:
        journal.append(
            {
                'event': 'snapshot_written',
                'kind': 'packages',
                'source': source,
                'count': len(items),
            }
        )
    return payload


def write_raw_view(
    *,
    path: Path,
    domain: str,
    candidates: list[dict[str, object]],
    source: str,
    journal: Any | None = None,
) -> dict[str, object]:
    """Persist an inventory whose actions are merged from the decision store by the UI.

    Extension drift and update rows use different identifiers, so keeping this snapshot
    action-free avoids duplicating the screen-specific decision merge rules here.
    """
    payload: dict[str, object] = {
        'generated_at': now_iso(),
        'domain': domain,
        'source': source,
        'items': candidates,
    }
    ViewSnapshotWriter(path=path).write(payload)
    if journal is not None:
        journal.append(
            {
                'event': 'snapshot_written',
                'kind': domain,
                'source': source,
                'count': len(candidates),
            }
        )
    return payload


def patch_updates_view_action(
    *,
    path: Path,
    package_id: str,
    action: str,
    source: str = 'decide',
    journal: Any | None = None,
) -> dict[str, object] | None:
    """Update one row's selected action in the latest view without recomputing versions.
    No-op (returns None) if no view exists yet or the id isn't in it."""
    current = ViewSnapshotReader(path=path).read()
    if current is None:
        return None
    items = current.get('items')
    if not isinstance(items, list):
        return None
    found = False
    next_items: list[dict[str, object]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get('package_id') == package_id:
            next_items.append({**item, 'action': action})
            found = True
        else:
            next_items.append(item)
    if not found:
        return None
    payload: dict[str, object] = {
        'generated_at': now_iso(),
        'domain': 'updates',
        'source': source,
        'items': next_items,
    }
    if isinstance(current.get('profile'), str):
        payload['profile'] = current['profile']
    ViewSnapshotWriter(path=path).write(payload)
    if journal is not None:
        journal.append(
            {
                'event': 'snapshot_patched',
                'kind': 'updates',
                'source': source,
                'item_id': package_id,
                'action': action,
            }
        )
    return payload


def patch_packages_view_action(
    *,
    path: Path,
    package_id: str,
    action: str,
    state: str | None = None,
    owner_id: str | None = None,
    source: str = 'decide',
    journal: Any | None = None,
) -> dict[str, object] | None:
    """Update one drift row's staged action (and optional owner_id) without rescanning."""
    current = ViewSnapshotReader(path=path).read()
    if current is None:
        return None
    items = current.get('items')
    if not isinstance(items, list):
        return None
    found = False
    next_items: list[dict[str, object]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get('package_id') != package_id:
            next_items.append(item)
            continue
        if state is not None and item.get('state') != state:
            next_items.append(item)
            continue
        row = {**item, 'action': action}
        if owner_id:
            row['owner_id'] = owner_id
        elif action != 'pick':
            row.pop('owner_id', None)
        next_items.append(row)
        found = True
    if not found:
        return None
    payload: dict[str, object] = {
        'generated_at': now_iso(),
        'domain': 'packages',
        'source': source,
        'items': next_items,
        'known_ids': current.get('known_ids') if isinstance(current.get('known_ids'), list) else [],
    }
    if isinstance(current.get('profile'), str):
        payload['profile'] = current['profile']
    ViewSnapshotWriter(path=path).write(payload)
    if journal is not None:
        journal.append(
            {
                'event': 'snapshot_patched',
                'kind': 'packages',
                'source': source,
                'item_id': package_id,
                'action': action,
            }
        )
    return payload


def patch_updates_view_actions(
    *,
    path: Path,
    actions: dict[str, str],
    source: str,
    journal: Any | None = None,
) -> dict[str, object] | None:
    current = ViewSnapshotReader(path=path).read()
    if current is None or not actions:
        return None
    items = current.get('items')
    if not isinstance(items, list):
        return None
    next_items: list[dict[str, object]] = []
    changed = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        package_id = item.get('package_id')
        if isinstance(package_id, str) and package_id in actions:
            next_items.append({**item, 'action': actions[package_id]})
            changed += 1
        else:
            next_items.append(item)
    if changed == 0:
        return None
    payload: dict[str, object] = {
        'generated_at': now_iso(),
        'domain': 'updates',
        'source': source,
        'items': next_items,
    }
    if isinstance(current.get('profile'), str):
        payload['profile'] = current['profile']
    ViewSnapshotWriter(path=path).write(payload)
    if journal is not None:
        journal.append(
            {
                'event': 'snapshot_patched',
                'kind': 'updates',
                'source': source,
                'count': changed,
            }
        )
    return payload
