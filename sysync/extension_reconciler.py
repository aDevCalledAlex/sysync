from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as _dt
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from sysync.doc_links import derive_extension_doc_url
from sysync.extension_manifest import ExtensionManifest, ExtensionManifestEditorProtocol, load_extension_manifest
from sysync.package_reconciler import UpdateCandidate
from sysync.extension_state import (
    ExtensionDetectorProtocol,
    ExtensionInstallerProtocol,
    VersionResolverProtocol,
    VsixDownloaderProtocol,
    list_cached_vsix,
    load_local_state,
    prune_old_vsix,
    prune_to_single_vsix,
    remove_cached_vsix,
    save_local_state,
    vsix_version_key,
)
from sysync.extension_undeclared_resolver import UndeclaredExtensionResolverProtocol


# Outdated is an update, not drift. cache_missing is auto-repaired on apply.
# cache_orphan is a leftover vsix for an id that is neither declared nor installed.
DRIFT_STATES = frozenset({'missing', 'undeclared', 'unresolvable', 'cache_orphan'})
_SYNC_STATES = frozenset({'missing', 'cache_missing'})
_PENDING_STATES = frozenset({'undeclared', 'cache_orphan'})


@dataclass(frozen=True)
class ExtensionDriftItem:
    id: str
    name: str | None
    state: str
    manifest_present: bool
    installed_version: str | None = None
    latest_version: str | None = None
    cache_present: bool = False
    description: str | None = None
    reason: str | None = None
    doc_url: str | None = None
    changelog_url: str | None = None


def _vsix_cached(cache_dir: Path, extension_id: str, version: str) -> bool:
    return (cache_dir / f'{extension_id}-{version}.vsix').exists()


def _any_vsix_cached(cache_dir: Path, extension_id: str, version: str | None = None) -> bool:
    if version is not None and version != 'unknown':
        return _vsix_cached(cache_dir, extension_id, version)
    return any(cache_dir.glob(f'{extension_id}-*.vsix'))


def compute_extension_drift(
    manifest: ExtensionManifest,
    installed: dict[str, str],
    target_versions: dict[str, str | None],
    cache_dir: Path,
) -> list[ExtensionDriftItem]:
    items: list[ExtensionDriftItem] = []
    declared_ids = {e.id.lower() for e in manifest.extensions}

    for entry in manifest.extensions:
        ext_id = entry.id.lower()
        inst_version = installed.get(ext_id)
        latest = target_versions.get(ext_id)

        doc_url = entry.references[0] if entry.references else derive_extension_doc_url(entry.id)

        if entry.source == 'preinstalled':
            items.append(ExtensionDriftItem(
                id=entry.id,
                name=entry.name,
                state='preinstalled',
                manifest_present=True,
                installed_version=inst_version,
                cache_present=_any_vsix_cached(cache_dir, ext_id, inst_version),
                description=entry.description,
                reason=entry.reason,
                doc_url=doc_url,
                changelog_url=entry.changelog_url,
            ))
            continue

        if latest is None:
            items.append(ExtensionDriftItem(
                id=entry.id,
                name=entry.name,
                state='unresolvable',
                manifest_present=True,
                installed_version=inst_version,
                cache_present=_any_vsix_cached(cache_dir, ext_id, inst_version),
                description=entry.description,
                reason=entry.reason,
                doc_url=doc_url,
                changelog_url=entry.changelog_url,
            ))
            continue

        cached = _vsix_cached(cache_dir, ext_id, latest)

        if inst_version is None:
            state = 'missing'
        elif inst_version != latest:
            state = 'outdated'
        elif not cached:
            state = 'cache_missing'
        else:
            state = 'correct'

        items.append(ExtensionDriftItem(
            id=entry.id,
            name=entry.name,
            state=state,
            manifest_present=True,
            installed_version=inst_version,
            latest_version=latest,
            cache_present=cached,
            description=entry.description,
            reason=entry.reason,
            doc_url=doc_url,
            changelog_url=entry.changelog_url,
        ))

    for ext_id, version in installed.items():
        if ext_id not in declared_ids:
            items.append(ExtensionDriftItem(
                id=ext_id,
                name=None,
                state='undeclared',
                manifest_present=False,
                installed_version=version,
                cache_present=_any_vsix_cached(cache_dir, ext_id, version),
            ))

    known_ids = {item.id.lower() for item in items}
    for ext_id, versions in list_cached_vsix(cache_dir).items():
        if ext_id in known_ids:
            continue
        items.append(ExtensionDriftItem(
            id=ext_id,
            name=None,
            state='cache_orphan',
            manifest_present=False,
            cache_present=True,
            latest_version=max(versions, key=vsix_version_key),
        ))

    return items


def _summarize(items: list[ExtensionDriftItem]) -> dict[str, int]:
    counts: dict[str, int] = {
        s: 0
        for s in (
            'correct',
            'missing',
            'outdated',
            'cache_missing',
            'undeclared',
            'cache_orphan',
            'unresolvable',
            'preinstalled',
        )
    }
    for item in items:
        counts[item.state] = counts.get(item.state, 0) + 1
    return counts


class ExtensionProgressProtocol(Protocol):
    def on_extension_action(self, action: dict[str, object]) -> None: ...


class ExtensionReconciler:
    def __init__(
        self,
        *,
        manifest_path: Path,
        local_state_path: Path,
        detector: ExtensionDetectorProtocol,
        resolver: VersionResolverProtocol,
        downloader: VsixDownloaderProtocol,
        installer: ExtensionInstallerProtocol,
        undeclared_resolver: UndeclaredExtensionResolverProtocol,
        manifest_editor: ExtensionManifestEditorProtocol,
        progress: ExtensionProgressProtocol | None = None,
    ) -> None:
        self._manifest_path = manifest_path
        self._local_state_path = local_state_path
        self._detector = detector
        self._resolver = resolver
        self._downloader = downloader
        self._installer = installer
        self._undeclared_resolver = undeclared_resolver
        self._manifest_editor = manifest_editor
        self._progress = progress

    def status(self) -> dict[str, object]:
        manifest = load_extension_manifest(self._manifest_path)
        local_state = load_local_state(self._local_state_path)
        installed = {ext.id: ext.version for ext in self._detector.list_installed()}
        target_versions = self._target_versions(manifest)
        items = compute_extension_drift(manifest, installed, target_versions, local_state.vsix_cache_dir)
        summary = _summarize(items)
        return {
            'has_drift': any(item.state in DRIFT_STATES for item in items),
            'items': [_item_to_dict(i) for i in items],
            'summary': summary,
        }

    def sync(self) -> int:
        exit_code = self.sync_declared()
        if exit_code != 0:
            return exit_code
        undeclared = self.pending_candidates()
        if undeclared:
            decisions = self._undeclared_resolver.resolve(undeclared)
            return self.apply_decisions(decisions)
        return 0

    def sync_declared(self, *, journal: object | None = None, run_id: str | None = None) -> int:
        items, cache_dir = self._drift_items()
        _prune_extra_vsix(items, cache_dir)
        for item in items:
            if item.state not in _SYNC_STATES:
                continue
            exit_code = self._process_declared_item(item, cache_dir, journal=journal, run_id=run_id)
            if exit_code != 0:
                return exit_code
        self._save_state(cache_dir)
        return 0

    def pending_candidates(self) -> list[ExtensionDriftItem]:
        items, _cache_dir = self._drift_items()
        return [item for item in items if item.state in _PENDING_STATES]

    def inventory_items(self) -> list[ExtensionDriftItem]:
        items, _cache_dir = self._drift_items()
        return [item for item in items if item.state != 'outdated']

    def apply_decisions(
        self,
        decisions: list[dict[str, object]],
        *,
        journal: object | None = None,
        run_id: str | None = None,
    ) -> int:
        local_state = load_local_state(self._local_state_path)
        cache_dir = local_state.vsix_cache_dir
        installed = {ext.id.lower(): ext.version for ext in self._detector.list_installed()}
        for decision in decisions:
            action = str(decision['action'])
            ext_id = str(decision['extension_id'])
            if action not in ('add', 'remove', 'uninstall'):
                continue
            payload = {'kind': action, 'extension_id': ext_id}
            from_version = installed.get(ext_id.lower())
            extra = {'from_version': from_version} if from_version else None
            _journal_extension(journal, run_id, event='action_started', item_id=ext_id, action=action, extra=extra)
            if self._progress is not None:
                self._progress.on_extension_action({**payload, 'phase': 'start'})
            if action == 'add':
                self._manifest_editor.add_extension(ext_id)
            else:
                if from_version:
                    exit_code = self._installer.uninstall(ext_id)
                    if exit_code != 0:
                        _journal_extension(
                            journal,
                            run_id,
                            event='action_finished',
                            item_id=ext_id,
                            action=action,
                            outcome='failure',
                            extra=extra,
                        )
                        if self._progress is not None:
                            self._progress.on_extension_action({**payload, 'phase': 'failure'})
                        return exit_code
                remove_cached_vsix(cache_dir, ext_id)
                if action == 'remove':
                    self._manifest_editor.remove_extension(ext_id)
            _journal_extension(
                journal,
                run_id,
                event='action_finished',
                item_id=ext_id,
                action=action,
                outcome='success',
                extra=extra,
            )
            if self._progress is not None:
                self._progress.on_extension_action({**payload, 'phase': 'success'})
        self._save_state(cache_dir)
        return 0

    def pending_updates(self) -> list[UpdateCandidate]:
        return [
            candidate
            for candidate in self.inventory_updates()
            if candidate.current_version != candidate.latest_version
        ]

    def inventory_updates(self) -> list[UpdateCandidate]:
        items, _cache_dir = self._drift_items()
        candidates: list[UpdateCandidate] = []
        for item in items:
            if item.state not in {'correct', 'cache_missing', 'outdated', 'preinstalled'}:
                continue
            if not item.installed_version:
                continue
            candidates.append(
                UpdateCandidate(
                    package_id=item.id,
                    source='extension',
                    channel=None,
                    app_id=None,
                    current_version=item.installed_version,
                    latest_version=item.latest_version or item.installed_version,
                    display_name=item.name,
                    description=item.description,
                    reason=item.reason,
                    doc_url=item.doc_url,
                    changelog_url=item.changelog_url,
                )
            )
        return sorted(candidates, key=lambda candidate: candidate.package_id)

    def apply_updates(
        self,
        decisions: list[dict[str, object]],
        *,
        snapshot: dict | None = None,
        log_writer: object | None = None,
        on_phase: object | None = None,
        include_manual_ids: frozenset[str] = frozenset(),
        run_id: str | None = None,
        journal: object | None = None,
    ) -> int:
        del snapshot, include_manual_ids
        skipped_ids = {
            str(decision['package_id']).lower()
            for decision in decisions
            if decision.get('action') == 'skip' and 'package_id' in decision
        }
        items, cache_dir = self._drift_items()
        if on_phase is not None:
            on_phase('checking marketplace')
        for item in items:
            if item.state != 'outdated' or item.id.lower() in skipped_ids:
                continue
            exit_code = self._process_declared_item(
                item, cache_dir, journal=journal, run_id=run_id, journal_kind='apply-updates'
            )
            if log_writer is not None:
                log_writer.append(
                    {
                        'run_id': run_id,
                        'package_id': item.id,
                        'source': 'extension',
                        'channel': None,
                        'app_id': None,
                        'from_version': item.installed_version,
                        'to_version': item.latest_version,
                        'outcome': 'success' if exit_code == 0 else 'failure',
                    }
                )
            if exit_code != 0:
                return exit_code
        self._save_state(cache_dir)
        return 0

    def _drift_items(self) -> tuple[list[ExtensionDriftItem], Path]:
        manifest = load_extension_manifest(self._manifest_path)
        local_state = load_local_state(self._local_state_path)
        installed = {ext.id: ext.version for ext in self._detector.list_installed()}
        target_versions = self._target_versions(manifest)
        items = compute_extension_drift(manifest, installed, target_versions, local_state.vsix_cache_dir)
        return items, local_state.vsix_cache_dir

    def _process_declared_item(
        self,
        item: ExtensionDriftItem,
        cache_dir: Path,
        *,
        journal: object | None = None,
        run_id: str | None = None,
        journal_kind: str = 'apply',
    ) -> int:
        action = _recommended_action(item)
        payload = {'kind': action, 'extension_id': item.id}
        extra = _extension_version_fields(item.installed_version, item.latest_version)
        _journal_extension(
            journal,
            run_id,
            event='action_started',
            item_id=item.id,
            action=action,
            extra=extra,
            kind=journal_kind,
        )
        if self._progress is not None:
            self._progress.on_extension_action({**payload, 'phase': 'start'})
        ext_id = item.id.lower()
        version = item.latest_version
        vsix_path = cache_dir / f'{ext_id}-{version}.vsix'
        if not vsix_path.exists():
            downloaded = self._downloader.download(ext_id, version, cache_dir)
            if downloaded is None:
                _journal_extension(
                    journal,
                    run_id,
                    event='action_finished',
                    item_id=item.id,
                    action=action,
                    outcome='failure',
                    extra=extra,
                    kind=journal_kind,
                )
                if self._progress is not None:
                    self._progress.on_extension_action({**payload, 'phase': 'failure'})
                return 1
            vsix_path = downloaded
        prune_old_vsix(cache_dir, ext_id, version)
        if item.state in ('missing', 'outdated'):
            exit_code = self._installer.install(vsix_path, item.id)
            if exit_code != 0:
                _journal_extension(
                    journal,
                    run_id,
                    event='action_finished',
                    item_id=item.id,
                    action=action,
                    outcome='failure',
                    extra=extra,
                    kind=journal_kind,
                )
                if self._progress is not None:
                    self._progress.on_extension_action({**payload, 'phase': 'failure'})
                return exit_code
        _journal_extension(
            journal,
            run_id,
            event='action_finished',
            item_id=item.id,
            action=action,
            outcome='success',
            extra=extra,
            kind=journal_kind,
        )
        if self._progress is not None:
            self._progress.on_extension_action({**payload, 'phase': 'success'})
        return 0

    def _save_state(self, cache_dir: Path) -> None:
        ts = _dt.datetime.now(_dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        save_local_state(self._local_state_path, vsix_cache_dir=cache_dir, last_sync_ts=ts)

    def verify(self) -> dict[str, object]:
        return self.status()

    def update_status(self) -> dict[str, object]:
        return {'has_drift': False}

    def update(self) -> int:
        return 0

    def _target_versions(self, manifest: ExtensionManifest) -> dict[str, str | None]:
        to_resolve = [
            entry for entry in manifest.extensions
            if entry.source != 'preinstalled' and entry.version is None
        ]
        resolved: dict[str, str | None] = {}
        if to_resolve:
            with ThreadPoolExecutor(max_workers=min(16, len(to_resolve))) as pool:
                versions = pool.map(lambda entry: self._resolver.resolve_latest(entry.id), to_resolve)
                resolved = {entry.id.lower(): version for entry, version in zip(to_resolve, versions)}

        result: dict[str, str | None] = {}
        for entry in manifest.extensions:
            ext_id = entry.id.lower()
            if entry.source == 'preinstalled':
                result[ext_id] = None
            elif entry.version is not None:
                result[ext_id] = entry.version
            else:
                result[ext_id] = resolved.get(ext_id)
        return result


def _extension_version_fields(from_version: str | None, to_version: str | None) -> dict[str, object]:
    extra: dict[str, object] = {}
    if from_version is not None:
        extra['from_version'] = from_version
    if to_version is not None:
        extra['to_version'] = to_version
    return extra


def _journal_extension(
    journal: object | None,
    run_id: str | None,
    *,
    event: str,
    item_id: str,
    action: str,
    outcome: str | None = None,
    extra: dict[str, object] | None = None,
    kind: str = 'apply',
) -> None:
    if journal is None or run_id is None:
        return
    payload: dict[str, object] = {
        'run_id': run_id,
        'event': event,
        'kind': kind,
        'domain': 'extensions',
        'item_id': item_id,
        'action': action,
    }
    if outcome is not None:
        payload['outcome'] = outcome
    if extra:
        for key in ('from_version', 'to_version'):
            if extra.get(key) is not None:
                payload[key] = extra[key]
    journal.append(payload)


def _prune_extra_vsix(items: list[ExtensionDriftItem], cache_dir: Path) -> None:
    preferred: dict[str, str | None] = {}
    for item in items:
        ext_id = item.id.lower()
        if item.latest_version:
            preferred[ext_id] = item.latest_version
        elif item.installed_version:
            preferred[ext_id] = item.installed_version
        else:
            preferred.setdefault(ext_id, None)
    for ext_id in list_cached_vsix(cache_dir):
        prune_to_single_vsix(cache_dir, ext_id, preferred.get(ext_id))


def _item_to_dict(item: ExtensionDriftItem) -> dict[str, object]:
    return {
        'id': item.id,
        'name': item.name,
        'state': item.state,
        'manifest_present': item.manifest_present,
        'installed_present': item.installed_version is not None,
        'installed_version': item.installed_version,
        'latest_version': item.latest_version,
        'cache_present': item.cache_present,
        'action': _recommended_action(item),
        'description': item.description,
        'reason': item.reason,
        'doc_url': item.doc_url,
        'changelog_url': item.changelog_url,
    }


def _recommended_action(item: ExtensionDriftItem) -> str:
    if not item.manifest_present:
        return 'remove'
    if item.latest_version is None:
        return 'skip'
    if not item.cache_present and item.state in ('missing', 'outdated'):
        return 'download+install'
    if item.state == 'cache_missing':
        return 'download'
    if not item.cache_present:
        return 'download'
    if item.state in ('missing', 'outdated'):
        return 'install'
    return 'skip'
