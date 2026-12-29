from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Callable, Protocol
import uuid

from sysync.manifest_editing import PackageDescriptor, ResolutionCandidate, UndeclaredCandidate
from sysync.package_model import PackageAction, slugify
from sysync.package_state import (
    CommandRunner,
    DesiredPackage,
    collect_current_state_details,
    resolve_argv,
)
from sysync.sources.base import CommandRunnerProtocol
from sysync.sources.winget import parse_winget_table
from sysync.update_log import now_iso
from sysync.version_adapters import VERSION_ADAPTERS, is_already_current, read_real_version
from sysync.version_change import version_change_level
from sysync.sources.registry import (
    discovery_sources,
    is_managed_record,
    manifest_source_for_record,
    source_for_desired_package,
    source_for_record,
)

class PackageStateDetectorProtocol(Protocol):
    def current_state(self) -> dict[str, Any]: ...


class PackageManagerProtocol(Protocol):
    def install_brew_formula(self, package_id: str) -> None: ...
    def uninstall_brew_formula(self, package_id: str) -> None: ...
    def install_brew_cask(self, package_id: str) -> None: ...
    def uninstall_brew_cask(self, package_id: str) -> None: ...
    def install_pipx(self, package_id: str) -> None: ...
    def uninstall_pipx(self, package_id: str) -> None: ...
    def install_npm(self, package_id: str) -> None: ...
    def uninstall_npm(self, package_id: str) -> None: ...
    def install_mas(self, app_id: int) -> None: ...
    def uninstall_mas(self, app_id: int) -> None: ...
    def install_winget(self, package_id: str) -> None: ...
    def uninstall_winget(self, package_id: str) -> None: ...
    def update_brew_formula(self, package_id: str) -> None: ...
    def update_brew_cask(self, package_id: str) -> None: ...
    def update_pipx(self, package_id: str) -> None: ...
    def update_npm(self, package_id: str) -> None: ...
    def update_mas(self, app_id: int) -> None: ...
    def update_winget(self, package_id: str) -> None: ...
    def open_ios_app_store_page(self, app_id: int) -> None: ...
    def install_script(self, package_id: str, shell: str, cmd: str) -> None: ...
    def install_url(self, package_id: str, url: str) -> None: ...
    def uninstall_manual_app(self, path: str) -> None: ...
    def has_mas_app(self, app_id: int) -> bool: ...


class PackageProgressProtocol(Protocol):
    def on_package_action(self, action: dict[str, object]) -> None: ...


class UpdateLogWriterProtocol(Protocol):
    def append(self, entry: dict[str, object]) -> None: ...


class UndeclaredResolverProtocol(Protocol):
    def resolve(self, candidates: list[ResolutionCandidate]) -> list[dict[str, object]]: ...


class ManifestEditorProtocol(Protocol):
    def add_candidate(self, candidate: ResolutionCandidate, *, manifest_source: str | None = None) -> None: ...
    def move_candidate(self, candidate: ResolutionCandidate, *, manifest_source: str | None = None) -> None: ...
    def remove_candidate(self, candidate: ResolutionCandidate) -> None: ...
    def set_owner(self, package_id: str, owner_id: str) -> None: ...


class PackageStateDetector:
    def __init__(self, *, machine_manifest_path, metadata_path, runner: CommandRunner | None = None, platform: str = 'mac'):
        self._machine_manifest_path = machine_manifest_path
        self._metadata_path = metadata_path
        self._runner = runner or CommandRunner()
        self._platform = platform

    def current_state(self, *, on_source_checked: Callable[[str], None] | None = None) -> dict[str, Any]:
        return collect_current_state_details(
            self._machine_manifest_path,
            metadata_path=self._metadata_path,
            runner=self._runner,
            platform=self._platform,
            on_source_checked=on_source_checked,
        )


class ShellPackageManager:
    def __init__(
        self, runner: CommandRunner | None = None, *, platform: str = 'mac', repo_root: Path | None = None
    ) -> None:
        self._runner = runner or CommandRunner()
        self._platform = platform
        self._repo_root = repo_root

    def install_brew_formula(self, package_id: str) -> None:
        self._runner.run(['brew', 'install', package_id])

    def uninstall_brew_formula(self, package_id: str) -> None:
        self._runner.run(['brew', 'uninstall', package_id])

    def install_brew_cask(self, package_id: str) -> None:
        self._runner.run(['brew', 'install', '--cask', package_id])

    def uninstall_brew_cask(self, package_id: str) -> None:
        self._runner.run(['brew', 'uninstall', '--cask', package_id])

    def install_pipx(self, package_id: str) -> None:
        self._runner.run(['pipx', 'install', package_id])

    def uninstall_pipx(self, package_id: str) -> None:
        self._runner.run(['pipx', 'uninstall', package_id])

    def install_npm(self, package_id: str) -> None:
        self._runner.run(['npm', 'install', '-g', package_id])

    def uninstall_npm(self, package_id: str) -> None:
        self._runner.run(['npm', 'uninstall', '-g', package_id])

    def install_mas(self, app_id: int) -> None:
        self._runner.run(['mas', 'install', str(app_id)])

    def uninstall_mas(self, app_id: int) -> None:
        self._runner.run(['mas', 'uninstall', str(app_id)])

    def install_winget(self, package_id: str) -> None:
        self._runner.run(
            [
                'winget', 'install', '--id', package_id, '-e',
                '--accept-package-agreements', '--accept-source-agreements', '--disable-interactivity',
            ]
        )

    def uninstall_winget(self, package_id: str) -> None:
        self._runner.run(
            ['winget', 'uninstall', '--id', package_id, '-e', '--accept-source-agreements', '--disable-interactivity']
        )

    def update_brew_formula(self, package_id: str) -> None:
        self._runner.run(['brew', 'upgrade', package_id])

    def update_brew_cask(self, package_id: str) -> None:
        self._runner.run(['brew', 'upgrade', '--cask', package_id])

    def update_pipx(self, package_id: str) -> None:
        self._runner.run(['pipx', 'upgrade', package_id])

    def update_npm(self, package_id: str) -> None:
        self._runner.run(['npm', 'update', '-g', package_id])

    def update_mas(self, app_id: int) -> None:
        # Since CVE-2025-43411 hardened installd, `mas` requires root for every
        # install/update. Use an absolute mas path so /etc/sudoers.d/sysync can match
        # exactly (`sudo mas` via PATH is unreliable for sudoers). With the drop-in
        # installed this is passwordless; without it, sudo may still prompt when a TTY
        # or askpass is available.
        mas = shutil.which('mas')
        if mas is None:
            raise FileNotFoundError('mas not found on PATH')
        self._runner.run(['sudo', mas, 'update', str(app_id)])

    def update_winget(self, package_id: str) -> None:
        self._runner.run(
            [
                'winget', 'upgrade', '--id', package_id, '-e',
                '--accept-package-agreements', '--accept-source-agreements', '--disable-interactivity',
            ]
        )

    def open_ios_app_store_page(self, app_id: int) -> None:
        # `mas` doesn't track iOS/iPadOS App Store apps at all -- there's no CLI update
        # path, so the best we can do is open the app's page for the user to update it
        # themselves, same as the mechanism that used to exist for `mas` before it got a
        # real `sudo mas update` path.
        self._runner.run(['open', f'macappstore://apps.apple.com/app/id{app_id}'])

    def install_script(self, package_id: str, shell: str, cmd: str) -> None:
        env = None
        if self._repo_root is not None:
            env = dict(os.environ)
            env['solorepo'] = str(self._repo_root)
        if shell == 'bash':
            self._runner.run(['bash', '-lc', cmd], env=env)
            return
        if shell in {'powershell', 'pwsh'}:
            executable = 'pwsh' if shell == 'pwsh' else 'powershell'
            self._runner.run([executable, '-NoProfile', '-Command', cmd], env=env)
            return
        raise NotImplementedError(f'Script installs are not implemented for shell "{shell}" on package "{package_id}"')

    def install_url(self, package_id: str, url: str) -> None:
        if self._platform == 'mac':
            self._install_url_on_mac(url)
            return
        if self._platform == 'windows':
            raise NotImplementedError(f'URL installs are not implemented yet for Windows packages like "{package_id}"')
        raise NotImplementedError(f'URL installs are not implemented for platform "{self._platform}"')

    def uninstall_manual_app(self, path: str) -> None:
        app_path = Path(path)
        # Brew cask uninstall often already removed the .app; a second "manual" trash
        # action for the same package must be a no-op, not a crash.
        if not app_path.exists():
            return
        trash_dir = Path.home() / '.Trash'
        trash_dir.mkdir(parents=True, exist_ok=True)
        target = trash_dir / app_path.name
        counter = 2
        while target.exists():
            target = trash_dir / f'{app_path.stem} {counter}{app_path.suffix}'
            counter += 1
        shutil.move(str(app_path), str(target))

    def has_mas_app(self, app_id: int) -> bool:
        try:
            self._runner.run(['mas', 'info', str(app_id)])
            return True
        except subprocess.CalledProcessError:
            return False

    def _install_url_on_mac(self, url: str) -> None:
        with tempfile.TemporaryDirectory(prefix='sysync-url-install-') as temp_dir_name:
            temp_dir = Path(temp_dir_name)
            dmg_path = temp_dir / 'download.dmg'
            self._runner.run(['curl', '-L', url, '-o', str(dmg_path)])
            mount_output = self._runner.run(['hdiutil', 'attach', str(dmg_path), '-nobrowse']).stdout
            volume = _extract_mounted_volume(mount_output)
            if volume is None:
                raise subprocess.CalledProcessError(returncode=1, cmd=['hdiutil', 'attach', str(dmg_path)])
            app_path = _find_first_app_bundle(Path(volume))
            if app_path is None:
                self._runner.run(['hdiutil', 'detach', volume, '-quiet'])
                raise subprocess.CalledProcessError(returncode=1, cmd=['find', volume, '-name', '*.app'])
            self._runner.run(['cp', '-R', str(app_path), '/Applications/'])
            self._runner.run(['hdiutil', 'detach', volume, '-quiet'])


class PackageReconciler:
    def __init__(
        self,
        *,
        detector: PackageStateDetectorProtocol,
        manager: PackageManagerProtocol,
        progress: PackageProgressProtocol | None = None,
        undeclared_resolver: UndeclaredResolverProtocol | None = None,
        manifest_editor: ManifestEditorProtocol | None = None,
        runner: CommandRunnerProtocol | None = None,
        platform: str | None = None,
        manual_update_reader: Callable[[], list[dict[str, object]]] | None = None,
    ) -> None:
        self._detector = detector
        self._manager = manager
        self._progress = progress
        self._undeclared_resolver = undeclared_resolver
        self._manifest_editor = manifest_editor
        self._runner = runner or CommandRunner()
        self._platform = platform
        self._manual_update_reader = manual_update_reader

    def status(self) -> dict[str, object]:
        snapshot = self._detector.current_state()
        report = snapshot['report']
        actions = build_sync_actions(snapshot)
        resolution_candidates = build_resolution_candidates(snapshot)
        return {
            'has_drift': any(
                report['summary'][state] > 0 for state in ('missing', 'wrong_source', 'multi_source', 'undeclared')
            ),
            'report': report,
            'actions': [action.to_dict() for action in actions],
            'undeclared_candidates': [candidate.to_dict() for candidate in resolution_candidates],
        }

    def update_status(self) -> dict[str, object]:
        snapshot = self._detector.current_state()
        actions = build_update_actions(snapshot)
        return {
            'has_drift': bool(actions),
            'actions': [action.to_dict() for action in actions],
        }

    def sync(self) -> int:
        snapshot = self._detector.current_state()
        decisions: list[dict[str, object]] = []
        if self._undeclared_resolver is not None:
            candidates = build_resolution_candidates(snapshot)
            if candidates:
                decisions = self._undeclared_resolver.resolve(candidates)
        return self.apply_decisions(decisions, snapshot=snapshot)

    def apply_decisions(
        self,
        decisions: list[dict[str, object]],
        *,
        snapshot: dict[str, Any] | None = None,
        journal: object | None = None,
        run_id: str | None = None,
    ) -> int:
        if snapshot is None:
            snapshot = self._detector.current_state()
        try:
            machine_ids, moved_ids, skipped_ids = self._apply_resolution_decisions(
                snapshot, decisions, journal=journal, run_id=run_id
            )
        except Exception:
            # Resolution helpers already journaled + emitted progress failure.
            return 1
        if decisions:
            snapshot = self._detector.current_state()
        actions = build_sync_actions(
            snapshot,
            machine_resolution_package_ids=machine_ids,
            manifest_updated_package_ids=moved_ids,
            skipped_package_ids=skipped_ids,
        )
        for action in actions:
            payload = action.to_dict()
            from_version = (
                _version_from_snapshot(snapshot, action.package_id)
                or read_installed_version(self._runner, action)
                if action.kind == 'uninstall'
                else None
            )
            extra = {**payload, **_version_fields(from_version=from_version)}
            _journal_action(
                journal,
                run_id,
                event='action_started',
                domain='packages',
                item_id=action.package_id,
                action=action.kind,
                extra=extra,
            )
            if self._progress is not None:
                self._progress.on_package_action({**payload, 'phase': 'start'})
            try:
                self._apply_action(action)
            except Exception as err:
                error_text = _action_error_text(err)
                _journal_action(
                    journal,
                    run_id,
                    event='action_finished',
                    domain='packages',
                    item_id=action.package_id,
                    action=action.kind,
                    outcome='failure',
                    error=error_text,
                    extra=extra,
                )
                if self._progress is not None:
                    self._progress.on_package_action({**payload, 'phase': 'failure', 'error': error_text})
                return 1
            to_version = read_installed_version(self._runner, action) if action.kind == 'install' else None
            _journal_action(
                journal,
                run_id,
                event='action_finished',
                domain='packages',
                item_id=action.package_id,
                action=action.kind,
                outcome='success',
                extra={**extra, **_version_fields(from_version=from_version, to_version=to_version)},
            )
            if self._progress is not None:
                self._progress.on_package_action({**payload, 'phase': 'success'})
        return 0

    def verify(self) -> dict[str, object]:
        return self.status()

    def update(self) -> int:
        snapshot = self._detector.current_state()
        actions = build_update_actions(snapshot)
        try:
            for action in actions:
                if self._progress is not None:
                    self._progress.on_package_action(action.to_dict())
                self._apply_update_action(action)
        except subprocess.CalledProcessError:
            return 1
        return 0

    def _apply_action(self, action: PackageAction) -> None:
        if action.source == 'brew' and action.channel == 'formula':
            method = self._manager.install_brew_formula if action.kind == 'install' else self._manager.uninstall_brew_formula
            method(action.package_id)
            return
        if action.source == 'brew' and action.channel == 'cask':
            method = self._manager.install_brew_cask if action.kind == 'install' else self._manager.uninstall_brew_cask
            method(action.package_id)
            return
        if action.source == 'pipx':
            method = self._manager.install_pipx if action.kind == 'install' else self._manager.uninstall_pipx
            method(action.package_id)
            return
        if action.source == 'npm':
            method = self._manager.install_npm if action.kind == 'install' else self._manager.uninstall_npm
            method(action.package_id)
            return
        if action.source == 'mas' and action.app_id is not None:
            method = self._manager.install_mas if action.kind == 'install' else self._manager.uninstall_mas
            method(action.app_id)
            return
        if action.source == 'winget':
            method = self._manager.install_winget if action.kind == 'install' else self._manager.uninstall_winget
            method(action.package_id)
            return
        if action.source == 'script' and action.kind == 'install' and action.shell is not None and action.cmd is not None:
            self._manager.install_script(action.package_id, action.shell, action.cmd)
            return
        if action.source == 'url' and action.kind == 'install' and action.url is not None:
            self._manager.install_url(action.package_id, action.url)
            return
        if action.source == 'manual' and action.kind == 'uninstall' and action.path is not None:
            self._manager.uninstall_manual_app(action.path)

    def _apply_update_action(self, action: PackageAction) -> None:
        if action.source == 'brew' and action.channel == 'formula':
            self._manager.update_brew_formula(action.package_id)
            return
        if action.source == 'brew' and action.channel == 'cask':
            self._manager.update_brew_cask(action.package_id)
            return
        if action.source == 'pipx':
            self._manager.update_pipx(action.package_id)
            return
        if action.source == 'npm':
            self._manager.update_npm(action.package_id)
            return
        if action.source == 'mas' and action.app_id is not None:
            self._manager.update_mas(action.app_id)
            return
        if action.source == 'winget':
            self._manager.update_winget(action.package_id)
            return
        if action.source == 'ios' and action.app_id is not None:
            self._manager.open_ios_app_store_page(action.app_id)

    def pending_candidates(self, *, on_source_checked: Callable[[str], None] | None = None) -> list[ResolutionCandidate]:
        kwargs = {} if on_source_checked is None else {'on_source_checked': on_source_checked}
        return build_resolution_candidates(self._detector.current_state(**kwargs))

    def pending_candidates_with_known_ids(
        self, *, on_source_checked: Callable[[str], None] | None = None
    ) -> tuple[list[ResolutionCandidate], list[str]]:
        """Same detection pass as pending_candidates(), but also returns every known package
        id (declared or detected, correct or drifted) -- e.g. for an owner-picker autocomplete
        -- without requiring a second, separate full re-scan (`sysync status` also resolves
        every declared extension's version over the network, which is unrelated and much
        slower; callers that only need package ids shouldn't have to pay for that)."""
        kwargs = {} if on_source_checked is None else {'on_source_checked': on_source_checked}
        snapshot = self._detector.current_state(**kwargs)
        candidates = build_resolution_candidates(snapshot)
        known_ids = sorted({str(item['id']) for item in snapshot['report']['items']})
        return candidates, known_ids

    def inventory_candidates_with_known_ids(
        self, *, on_source_checked: Callable[[str], None] | None = None
    ) -> tuple[list[ResolutionCandidate], list[str]]:
        kwargs = {} if on_source_checked is None else {'on_source_checked': on_source_checked}
        snapshot = self._detector.current_state(**kwargs)
        candidates = build_inventory_candidates(snapshot)
        known_ids = sorted({str(item['id']) for item in snapshot['report']['items']})
        return candidates, known_ids

    def pending_updates(self, *, on_source_checked: Callable[[str], None] | None = None, include_current: bool = False) -> list[UpdateCandidate]:
        def on_detect(source: str) -> None:
            if on_source_checked is not None:
                on_source_checked(f'detect:{source}')

        def on_outdated(source: str) -> None:
            if on_source_checked is not None:
                on_source_checked(f'outdated:{source}')

        snapshot = self._detector.current_state(on_source_checked=on_detect if on_source_checked else None)
        check = check_outdated_packages(
            self._runner,
            on_source_checked=on_outdated if on_source_checked else None,
            platform=self._platform,
        )
        ios_outdated = (
            check_outdated_ios(
                self._runner,
                snapshot['desired_packages'],
                snapshot['discovered_records'],
                on_checked=on_outdated if on_source_checked else None,
            )
            if self._platform is None or 'ios' in _supported_manifest_sources(self._platform)
            else {}
        )
        candidates = build_available_update_candidates(
            snapshot,
            {**check.outdated, **ios_outdated},
            cask_structural_risk_ids=check.cask_structural_risk_ids,
            runner=self._runner,
            include_current=include_current,
            installed_versions=collect_installed_versions(self._runner, snapshot) if include_current else None,
        )
        if self._manual_update_reader is not None:
            candidates.extend(build_manual_update_candidates(snapshot, self._manual_update_reader(), include_current=include_current))
            if on_source_checked is not None:
                on_source_checked('outdated:manual')
        return sorted(candidates, key=lambda candidate: candidate.package_id)

    def inventory_updates(self, *, on_source_checked: Callable[[str], None] | None = None) -> list[UpdateCandidate]:
        return self.pending_updates(on_source_checked=on_source_checked, include_current=True)

    def apply_updates(
        self,
        decisions: list[dict[str, object]],
        *,
        snapshot: dict[str, Any] | None = None,
        log_writer: UpdateLogWriterProtocol | None = None,
        on_phase: Callable[[str], None] | None = None,
        include_manual_ids: frozenset[str] = frozenset(),
        run_id: str | None = None,
        journal: object | None = None,
    ) -> int:
        del journal
        # Both of these are real, multi-second-or-more work (a full package detection scan,
        # then brew/mas/npm/pipx outdated checks) with nothing else to show for it otherwise --
        # a caller streaming this live would otherwise see nothing between the initial
        # "checking for updates" phase and the first per-package action for that whole time.
        def on_detect(source: str) -> None:
            if on_phase is not None:
                on_phase(f'checking {source} · installed')

        def on_outdated(source: str) -> None:
            if on_phase is not None:
                on_phase(f'checking {source} · updates')

        detect_kwargs = {} if on_phase is None else {'on_source_checked': on_detect}
        if snapshot is None:
            snapshot = self._detector.current_state(**detect_kwargs)
        check = check_outdated_packages(
            self._runner,
            on_source_checked=None if on_phase is None else on_outdated,
            platform=self._platform,
        )
        ios_outdated = (
            check_outdated_ios(
                self._runner,
                snapshot['desired_packages'],
                snapshot['discovered_records'],
                on_checked=None if on_phase is None else on_outdated,
            )
            if self._platform is None or 'ios' in _supported_manifest_sources(self._platform)
            else {}
        )
        candidates = build_available_update_candidates(
            snapshot,
            {**check.outdated, **ios_outdated},
            cask_structural_risk_ids=check.cask_structural_risk_ids,
            runner=self._runner,
        )
        desired_packages: dict[str, DesiredPackage] = snapshot['desired_packages']
        skipped_ids = {
            str(decision['package_id'])
            for decision in decisions
            if decision.get('action') == 'skip' and 'package_id' in decision
        }
        # A manual package is opt-in, not opt-out: staging it as 'update' (same as any other
        # decision) or passing it via --include both count as "yes, run this one" -- neither
        # alone is required, either is sufficient.
        include_ids = set(include_manual_ids) | {
            str(decision['package_id'])
            for decision in decisions
            if decision.get('action') == 'update' and 'package_id' in decision
        }
        run_id = run_id or uuid.uuid4().hex[:12]
        for candidate in candidates:
            if candidate.package_id in skipped_ids:
                continue
            if candidate.requires_manual_update and candidate.package_id not in include_ids:
                if log_writer is not None:
                    log_writer.append(
                        {
                            'run_id': run_id,
                            'timestamp': now_iso(),
                            'package_id': candidate.package_id,
                            'source': candidate.source,
                            'channel': candidate.channel,
                            'app_id': candidate.app_id,
                            'from_version': candidate.current_version,
                            'to_version': candidate.latest_version,
                            'outcome': 'skipped_manual',
                        }
                    )
                continue
            log_entry = {
                'run_id': run_id,
                'timestamp': now_iso(),
                'package_id': candidate.package_id,
                'source': candidate.source,
                'channel': candidate.channel,
                'app_id': candidate.app_id,
                'from_version': candidate.current_version,
                'to_version': candidate.latest_version,
            }
            if candidate.requires_manual_update:
                payload = {'kind': 'update', 'source': candidate.source, 'package_id': candidate.package_id}
                if self._progress is not None:
                    self._progress.on_package_action({**payload, 'phase': 'start'})
                # Deliberately the *same* update path as any other package of that
                # source/channel (not a bypass like a raw `brew fetch` + `open` on the .pkg
                # directly) -- a bypass leaves the source's own bookkeeping thinking the old
                # version is still installed even after a real, successful manual install,
                # so it re-offers the "update" forever. Whatever interactive authorization
                # this needs (a pkg installer's admin prompt, mas's post-CVE-2025-43411 sudo
                # requirement), macOS can still show that prompt to the logged-in user even
                # though this subprocess has no TTY of its own -- confirmed empirically. For
                # `ios` there's no CLI update path at all, so opening the App Store page is
                # the real action, not a fallback.
                if on_phase is not None:
                    on_phase(_manual_wait_message(candidate))
                manual_package = desired_packages.get(candidate.package_id)
                manual_action = _update_action_for_package(manual_package) if manual_package is not None else None
                try:
                    if manual_action is not None:
                        self._apply_update_action(manual_action)
                except subprocess.CalledProcessError as err:
                    error_text = _command_error_text(err)
                    if self._progress is not None:
                        self._progress.on_package_action({**payload, 'phase': 'failure', 'error': error_text})
                    if log_writer is not None:
                        log_writer.append({**log_entry, 'outcome': 'failure', 'error': error_text})
                    return 1
                if self._progress is not None:
                    self._progress.on_package_action({**payload, 'phase': 'success'})
                if log_writer is not None:
                    # Opening the App Store page can't confirm the update actually happened
                    # (no wait-for-completion mechanism exists for that GUI flow) -- unlike
                    # mas's real `sudo mas update` exit code, so keep that honestly distinct
                    # in the durable log rather than claiming an unverified `success`.
                    outcome = 'opened_app_store' if candidate.source == 'ios' else 'success'
                    log_writer.append({**log_entry, 'outcome': outcome, **_actual_to_version(self._runner, manual_action, log_entry)})
                continue
            package = desired_packages.get(candidate.package_id)
            action = _update_action_for_package(package) if package is not None else None
            if action is None:
                continue
            payload = action.to_dict()
            if self._progress is not None:
                self._progress.on_package_action({**payload, 'phase': 'start'})
            try:
                self._apply_update_action(action)
            except subprocess.CalledProcessError as err:
                error_text = _command_error_text(err)
                if self._progress is not None:
                    self._progress.on_package_action({**payload, 'phase': 'failure', 'error': error_text})
                if log_writer is not None:
                    log_writer.append({**log_entry, 'outcome': 'failure', 'error': error_text})
                return 1
            if self._progress is not None:
                self._progress.on_package_action({**payload, 'phase': 'success'})
            if log_writer is not None:
                log_writer.append({**log_entry, 'outcome': 'success', **_actual_to_version(self._runner, action, log_entry)})
        return 0

    def _apply_resolution_decisions(
        self,
        snapshot: dict[str, Any],
        decisions: list[dict[str, object]],
        *,
        journal: object | None = None,
        run_id: str | None = None,
    ) -> tuple[set[str], set[str], set[str]]:
        candidates = build_inventory_candidates(snapshot)
        if not candidates:
            return set(), set(), set()

        candidate_by_key = {(candidate.package_id, candidate.state): candidate for candidate in candidates}
        candidate_by_id = {candidate.package_id: candidate for candidate in candidates}
        machine_ids: set[str] = set()
        moved_ids: set[str] = set()
        skipped_ids: set[str] = set()
        for resolution in decisions:
            package_id = resolution.get('package_id')
            action = resolution.get('action')
            state = resolution.get('state')
            if not isinstance(package_id, str):
                continue
            if isinstance(state, str):
                candidate = candidate_by_key.get((package_id, state))
            else:
                candidate = candidate_by_id.get(package_id)
            if candidate is None:
                continue
            if action in ('declare', 'redeclare') and self._manifest_editor is not None:
                manifest_source = resolution.get('manifest_source')
                manifest_source = manifest_source if isinstance(manifest_source, str) else None
                if manifest_source == 'mas' and candidate.target.app_id is not None:
                    if not self._manager.has_mas_app(candidate.target.app_id):
                        continue
                _emit_package_progress(
                    self._progress,
                    package_id=package_id,
                    kind=str(action),
                    phase='start',
                )
                try:
                    if action == 'declare':
                        self._manifest_editor.add_candidate(candidate, manifest_source=manifest_source)
                    else:
                        self._manifest_editor.move_candidate(candidate, manifest_source=manifest_source)
                except Exception as err:
                    error_text = _action_error_text(err)
                    _emit_package_progress(
                        self._progress,
                        package_id=package_id,
                        kind=str(action),
                        phase='failure',
                        error=error_text,
                    )
                    _journal_action(
                        journal,
                        run_id,
                        event='action_finished',
                        domain='packages',
                        item_id=package_id,
                        action=str(action),
                        outcome='failure',
                        error=error_text,
                    )
                    raise
                moved_ids.add(package_id)
                _emit_package_progress(
                    self._progress,
                    package_id=package_id,
                    kind=str(action),
                    phase='success',
                )
                _journal_action(
                    journal,
                    run_id,
                    event='action_finished',
                    domain='packages',
                    item_id=package_id,
                    action=str(action),
                    outcome='success',
                    extra={'source': manifest_source} if manifest_source else None,
                )
            elif action in ('reinstall', 'uninstall'):
                machine_ids.add(package_id)
            elif action == 'remove' and self._manifest_editor is not None:
                _emit_package_progress(
                    self._progress,
                    package_id=package_id,
                    kind='remove',
                    phase='start',
                )
                try:
                    self._manifest_editor.remove_candidate(candidate)
                except Exception as err:
                    error_text = _action_error_text(err)
                    _emit_package_progress(
                        self._progress,
                        package_id=package_id,
                        kind='remove',
                        phase='failure',
                        error=error_text,
                    )
                    _journal_action(
                        journal,
                        run_id,
                        event='action_finished',
                        domain='packages',
                        item_id=package_id,
                        action='remove',
                        outcome='failure',
                        error=error_text,
                    )
                    raise
                if candidate.supports_uninstall:
                    machine_ids.add(package_id)
                _emit_package_progress(
                    self._progress,
                    package_id=package_id,
                    kind='remove',
                    phase='success',
                )
                _journal_action(
                    journal,
                    run_id,
                    event='action_finished',
                    domain='packages',
                    item_id=package_id,
                    action='remove',
                    outcome='success',
                )
            elif action == 'undeclare' and self._manifest_editor is not None:
                _emit_package_progress(
                    self._progress,
                    package_id=package_id,
                    kind='undeclare',
                    phase='start',
                )
                try:
                    self._manifest_editor.remove_candidate(candidate)
                except Exception as err:
                    error_text = _action_error_text(err)
                    _emit_package_progress(
                        self._progress,
                        package_id=package_id,
                        kind='undeclare',
                        phase='failure',
                        error=error_text,
                    )
                    _journal_action(
                        journal,
                        run_id,
                        event='action_finished',
                        domain='packages',
                        item_id=package_id,
                        action='undeclare',
                        outcome='failure',
                        error=error_text,
                    )
                    raise
                skipped_ids.add(package_id)
                _emit_package_progress(
                    self._progress,
                    package_id=package_id,
                    kind='undeclare',
                    phase='success',
                )
                _journal_action(
                    journal,
                    run_id,
                    event='action_finished',
                    domain='packages',
                    item_id=package_id,
                    action='undeclare',
                    outcome='success',
                )
            elif action == 'pick':
                owner_id = resolution.get('owner_id')
                _emit_package_progress(
                    self._progress,
                    package_id=package_id,
                    kind='pick',
                    phase='start',
                )
                if isinstance(owner_id, str) and owner_id and self._manifest_editor is not None:
                    self._manifest_editor.set_owner(package_id, owner_id)
                skipped_ids.add(package_id)
                _emit_package_progress(
                    self._progress,
                    package_id=package_id,
                    kind='pick',
                    phase='success',
                )
                _journal_action(
                    journal,
                    run_id,
                    event='action_finished',
                    domain='packages',
                    item_id=package_id,
                    action='pick',
                    outcome='success',
                )
            elif action == 'skip':
                skipped_ids.add(package_id)
            # 'install' (only offered for state == 'missing') is intentionally a no-op here:
            # the package is already correctly declared, so simply not skipping it lets
            # build_sync_actions's existing "install every non-skipped missing package"
            # pass install it normally -- no manifest edit or machine-side action needed.
        return machine_ids, moved_ids, skipped_ids


def build_sync_actions(
    snapshot: dict[str, Any],
    machine_resolution_package_ids: set[str] | None = None,
    manifest_updated_package_ids: set[str] | None = None,
    skipped_package_ids: set[str] | None = None,
) -> list[PackageAction]:
    report = snapshot['report']
    desired_packages: dict[str, DesiredPackage] = snapshot['desired_packages']
    discovered_records: list[dict[str, Any]] = snapshot['discovered_records']
    machine_resolution_package_ids = machine_resolution_package_ids or set()
    manifest_updated_package_ids = manifest_updated_package_ids or set()
    skipped_package_ids = skipped_package_ids or set()
    actions: list[PackageAction] = []

    for item in report['items']:
        if item['id'] in skipped_package_ids:
            continue
        state = item['state']
        if item.get('skip_reason'):
            continue
        if state in {'correct', 'skipped'}:
            if item['id'] in machine_resolution_package_ids:
                actions.extend(_uninstall_actions_for_records(_removable_records_for_item(item, discovered_records)))
            continue

        if state == 'missing':
            desired = desired_packages[item['id']]
            install_action = _install_action_for_package(desired)
            if install_action is not None:
                actions.append(install_action)
            continue

        if state == 'wrong_source':
            if item['id'] in manifest_updated_package_ids:
                continue
            desired = desired_packages[item['id']]
            if item['id'] in machine_resolution_package_ids:
                actions.extend(_uninstall_actions_for_records(_removable_records_for_item(item, discovered_records)))
            else:
                actions.extend(_uninstall_actions_for_records(_wrong_managed_records(item, desired, discovered_records)))
            install_action = _install_action_for_package(desired)
            if install_action is not None:
                actions.append(install_action)
            continue

        if state == 'multi_source':
            desired = desired_packages[item['id']]
            actions.extend(_uninstall_actions_for_records(_wrong_managed_records(item, desired, discovered_records)))
            continue

        if state == 'undeclared':
            if item['id'] in manifest_updated_package_ids:
                continue
            if item['id'] not in machine_resolution_package_ids:
                continue
            actions.extend(_uninstall_actions_for_records(_removable_records_for_item(item, discovered_records)))

    uninstall_actions = sorted(
        [action for action in actions if action.kind == 'uninstall'],
        key=lambda action: (action.source, action.channel or '', action.package_id, action.app_id or 0),
    )
    install_actions = sorted(
        [action for action in actions if action.kind == 'install'],
        key=lambda action: (action.source, action.channel or '', action.package_id, action.app_id or 0),
    )
    return uninstall_actions + install_actions


def build_resolution_candidates(snapshot: dict[str, Any]) -> list[ResolutionCandidate]:
    report = snapshot['report']
    discovered_records: list[dict[str, Any]] = snapshot['discovered_records']
    candidates: list[ResolutionCandidate] = []
    for item in report['items']:
        if item['state'] not in {'undeclared', 'wrong_source', 'missing'}:
            continue

        if item['state'] == 'missing':
            manifest = _manifest_descriptor_for_item(item, snapshot['desired_packages'])
            candidates.append(
                ResolutionCandidate(
                    package_id=item['id'],
                    state='missing',
                    manifest=manifest,
                    detected=PackageDescriptor(source=None),
                    target=manifest,
                    display_name=item.get('display_name'),
                    description=item.get('description'),
                    reason=item.get('reason'),
                    doc_url=item.get('doc_url'),
                    changelog_url=item.get('changelog_url'),
                )
            )
            continue

        records = [record for record in discovered_records if slugify(str(record['id'])) == slugify(str(item['id']))]
        if not records:
            continue
        preferred = _preferred_candidate_record(records)
        if preferred is None:
            continue
        candidates.append(
            ResolutionCandidate(
                package_id=item['id'],
                state=str(item['state']),
                manifest=_manifest_descriptor_for_item(item, snapshot['desired_packages']),
                detected=_detected_descriptor_for_record(preferred),
                target=_target_descriptor_for_record(preferred),
                supports_machine_resolution=_supports_machine_resolution(
                    snapshot['desired_packages'].get(str(item['id']))
                ),
                supports_uninstall=_supports_uninstall_for_item(item, discovered_records),
                display_name=item.get('display_name') or preferred.get('name'),
                description=item.get('description'),
                reason=item.get('reason'),
                doc_url=item.get('doc_url'),
                changelog_url=item.get('changelog_url'),
            )
        )
    return candidates


def build_inventory_candidates(snapshot: dict[str, Any]) -> list[ResolutionCandidate]:
    """Every declared or detected package, including correct/skipped, in report order."""
    drifted = {candidate.package_id: candidate for candidate in build_resolution_candidates(snapshot)}
    items: list[ResolutionCandidate] = []
    for item in snapshot['report']['items']:
        existing = drifted.get(str(item['id']))
        items.append(existing if existing is not None else _inventory_candidate_for_item(item, snapshot))
    return items


def _inventory_candidate_for_item(item: dict[str, Any], snapshot: dict[str, Any]) -> ResolutionCandidate:
    records = [record for record in snapshot['discovered_records'] if slugify(str(record['id'])) == slugify(str(item['id']))]
    preferred = _preferred_candidate_record(records) if records else None
    manifest = _manifest_descriptor_for_item(item, snapshot['desired_packages'])
    detected = _detected_descriptor_for_record(preferred) if preferred is not None else PackageDescriptor(source=None)
    target = _target_descriptor_for_record(preferred) if preferred is not None else manifest
    return ResolutionCandidate(
        package_id=str(item['id']),
        state=str(item['state']),
        manifest=manifest,
        detected=detected,
        target=target,
        supports_machine_resolution=_supports_machine_resolution(
            snapshot['desired_packages'].get(str(item['id']))
        ),
        supports_uninstall=_supports_uninstall_for_item(item, snapshot['discovered_records']),
        display_name=item.get('display_name') or (preferred.get('name') if preferred is not None else None),
        description=item.get('description'),
        reason=item.get('reason'),
        doc_url=item.get('doc_url'),
        changelog_url=item.get('changelog_url'),
        skip_reason=item.get('skip_reason'),
    )


def _supports_uninstall_for_item(item: dict[str, Any], discovered_records: list[dict[str, Any]]) -> bool:
    if item.get('skip_reason'):
        return False
    return any(
        source_for_record(record).build_uninstall_action(record) is not None
        for record in discovered_records
        if slugify(str(record['id'])) == slugify(str(item['id']))
    )


def build_undeclared_candidates(snapshot: dict[str, Any]) -> list[UndeclaredCandidate]:
    return [candidate for candidate in build_resolution_candidates(snapshot) if candidate.state == 'undeclared']


def build_update_actions(snapshot: dict[str, Any]) -> list[PackageAction]:
    desired_packages: dict[str, DesiredPackage] = snapshot['desired_packages']
    discovered_records: list[dict[str, Any]] = snapshot['discovered_records']
    actions: list[PackageAction] = []
    for package in desired_packages.values():
        if package.skip_reason:
            continue
        if package.source not in {'brew', 'pipx', 'npm', 'mas', 'winget'}:
            continue
        if not any(_record_satisfies_desired(record, package) for record in discovered_records):
            continue
        action = _update_action_for_package(package)
        if action is not None:
            actions.append(action)
    return sorted(
        actions,
        key=lambda action: (action.source, action.channel or '', action.package_id, action.app_id or 0),
    )


@dataclass(frozen=True)
class UpdateCandidate:
    package_id: str
    source: str
    channel: str | None
    app_id: int | None
    current_version: str
    latest_version: str
    display_name: str | None = None
    description: str | None = None
    reason: str | None = None
    doc_url: str | None = None
    changelog_url: str | None = None
    requires_manual_update: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            'package_id': self.package_id,
            'source': self.source,
            'channel': self.channel,
            'app_id': self.app_id,
            'current_version': self.current_version,
            'latest_version': self.latest_version,
            'change_level': version_change_level(self.current_version, self.latest_version),
            'display_name': self.display_name,
            'description': self.description,
            'reason': self.reason,
            'doc_url': self.doc_url,
            'changelog_url': self.changelog_url,
            'requires_manual_update': self.requires_manual_update,
        }


OutdatedKey = tuple[str, 'str | None', str]


@dataclass(frozen=True)
class OutdatedCheck:
    outdated: dict[OutdatedKey, tuple[str, str]]
    cask_structural_risk_ids: frozenset[str] = frozenset()


def _supported_manifest_sources(platform: str) -> frozenset[str]:
    return frozenset(source.manifest_source for source in discovery_sources(platform=platform))


def check_outdated_packages(
    runner: CommandRunnerProtocol,
    *,
    on_source_checked: Callable[[str], None] | None = None,
    platform: str | None = None,
) -> OutdatedCheck:
    """Real "is a newer version available" check, keyed by (source, channel, normalized_id)
    so it lines up with DesiredPackage.normalized_id. One source's command failing (missing
    tool, network hiccup, unexpected output shape) must not take down the others -- each is
    wrapped and simply contributes nothing on failure, same spirit as the rest of this
    codebase's per-source degradation."""
    checks: dict[str, Callable[[], dict[OutdatedKey, tuple[str, str]]]] = {
        'brew': lambda: _check_outdated_brew(runner),
        'mas': lambda: _check_outdated_mas(runner),
        'npm': lambda: _check_outdated_npm(),
        'pipx': lambda: _check_outdated_pipx(runner),
        'winget': lambda: _check_outdated_winget(runner),
    }
    if platform is not None:
        supported = _supported_manifest_sources(platform)
        checks = {
            name: check
            for name, check in checks.items()
            if name in supported or (name == 'brew' and 'cask' in supported)
        }
    outdated: dict[OutdatedKey, tuple[str, str]] = {}
    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        futures = {pool.submit(fn): name for name, fn in checks.items()}
        for future in as_completed(futures):
            name = futures[future]
            try:
                outdated.update(future.result())
            except Exception:
                pass
            if on_source_checked is not None:
                on_source_checked(name)
    cask_tokens = [key[2] for key in outdated if key[0] == 'brew' and key[1] == 'cask']
    cask_structural_risk_ids = _check_cask_structural_risk(runner, cask_tokens)
    return OutdatedCheck(outdated=outdated, cask_structural_risk_ids=cask_structural_risk_ids)


def _check_cask_structural_risk(runner: CommandRunnerProtocol, cask_tokens: list[str]) -> frozenset[str]:
    """A cask whose only installer is a raw `pkg` (no `app` bundle) can permanently desync
    from Homebrew's own Caskroom version bookkeeping once the underlying software
    self-updates outside Homebrew's awareness (confirmed via `displaylink`) -- flag these to
    require manual approval by default, same as mas/explicit-metadata packages, so a *future*
    cask matching this pattern is safe without anyone having to remember a metadata flag. A
    lookup failure contributes nothing (same graceful-degradation spirit as the per-source
    outdated checks above) rather than guessing either way."""
    if not cask_tokens:
        return frozenset()
    try:
        result = runner.run(['brew', 'info', '--cask', '--json=v2', *cask_tokens])
        payload = json.loads(result.stdout)
    except Exception:
        return frozenset()
    risky: set[str] = set()
    for entry in payload.get('casks', []):
        token = entry.get('token')
        if not token:
            continue
        artifact_kinds: set[str] = set()
        for artifact in entry.get('artifacts') or []:
            if isinstance(artifact, dict):
                artifact_kinds.update(artifact.keys())
        if 'pkg' in artifact_kinds and 'app' not in artifact_kinds:
            risky.add(slugify(str(token)))
    return frozenset(risky)


def _run_allow_nonzero(command: list[str]) -> subprocess.CompletedProcess[str]:
    # Some "list what's outdated" commands (npm, pip) exit non-zero precisely when there
    # *is* something to report -- unlike CommandRunner.run()'s check=True, we need the
    # output regardless of exit code here.
    return subprocess.run(resolve_argv(command), text=True, capture_output=True)


def _check_outdated_brew(runner: CommandRunnerProtocol) -> dict[OutdatedKey, tuple[str, str]]:
    result = runner.run(['brew', 'outdated', '--json=v2'])
    payload = json.loads(result.stdout)
    outdated: dict[OutdatedKey, tuple[str, str]] = {}
    for entry in payload.get('formulae', []):
        installed = entry.get('installed_versions') or []
        current = installed[0] if installed else None
        latest = entry.get('current_version')
        name = entry.get('name')
        if name and current and latest:
            outdated[('brew', 'formula', slugify(str(name)))] = (str(current), str(latest))
    for entry in payload.get('casks', []):
        installed = entry.get('installed_versions') or []
        current = installed[0] if installed else None
        latest = entry.get('current_version')
        name = entry.get('name')
        if name and current and latest:
            outdated[('brew', 'cask', slugify(str(name)))] = (str(current), str(latest))
    return outdated


_MAS_OUTDATED_RE = re.compile(r'^\d+\s+(?P<name>.+?)\s+\((?P<installed>[^ ]+)\s*->\s*(?P<latest>[^)]+)\)$')


def _check_outdated_mas(runner: CommandRunnerProtocol) -> dict[OutdatedKey, tuple[str, str]]:
    result = runner.run(['mas', 'outdated'])
    outdated: dict[OutdatedKey, tuple[str, str]] = {}
    for line in result.stdout.splitlines():
        match = _MAS_OUTDATED_RE.match(line.strip())
        if not match:
            continue
        outdated[('mas', None, slugify(match.group('name')))] = (
            match.group('installed').strip(),
            match.group('latest').strip(),
        )
    return outdated


def _check_outdated_npm() -> dict[OutdatedKey, tuple[str, str]]:
    result = _run_allow_nonzero(['npm', 'outdated', '-g', '--json'])
    if not result.stdout.strip():
        return {}
    payload = json.loads(result.stdout)
    outdated: dict[OutdatedKey, tuple[str, str]] = {}
    for name, info in payload.items():
        current = info.get('current')
        latest = info.get('latest')
        if current and latest:
            outdated[('npm', None, slugify(str(name)))] = (str(current), str(latest))
    return outdated


_PIP_INDEX_VERSIONS_RE = re.compile(r'^\S+\s+\(([^)]+)\)')


def _check_outdated_pipx(runner: CommandRunnerProtocol) -> dict[OutdatedKey, tuple[str, str]]:
    payload = json.loads(runner.run(['pipx', 'list', '--json']).stdout)
    outdated: dict[OutdatedKey, tuple[str, str]] = {}
    for name, venv in payload.get('venvs', {}).items():
        try:
            current = venv['metadata']['main_package']['package_version']
        except (KeyError, TypeError):
            continue
        result = _run_allow_nonzero(['pip', 'index', 'versions', name])
        first_line = result.stdout.splitlines()[0] if result.stdout.strip() else ''
        match = _PIP_INDEX_VERSIONS_RE.match(first_line.strip())
        if not match:
            continue
        latest = match.group(1).strip()
        if latest and latest != current:
            outdated[('pipx', None, slugify(str(name)))] = (str(current), latest)
    return outdated


def _check_outdated_winget(runner: CommandRunnerProtocol) -> dict[OutdatedKey, tuple[str, str]]:
    result = runner.run(['winget', 'upgrade', '--accept-source-agreements', '--disable-interactivity'])
    outdated: dict[OutdatedKey, tuple[str, str]] = {}
    for row in parse_winget_table(result.stdout):
        if row.get('Source', '').strip().lower() != 'winget':
            continue
        package_id = row.get('Id', '').strip()
        current = row.get('Version', '').strip()
        latest = row.get('Available', '').strip()
        if package_id and current and latest:
            outdated[('winget', None, slugify(package_id))] = (current, latest)
    return outdated


def _fetch_itunes_lookup(runner: CommandRunnerProtocol, app_id: int) -> dict[str, Any] | None:
    """The public iTunes Lookup API needs no auth and reports the current App Store
    version for any app by its numeric track id -- fails open (returns None) on any
    network hiccup, bad JSON, or empty result, same graceful-degradation spirit as the
    other per-source outdated checks in this file."""
    try:
        result = runner.run(['curl', '-s', '--max-time', '5', f'https://itunes.apple.com/lookup?id={app_id}'])
        payload = json.loads(result.stdout)
    except Exception:
        return None
    results = payload.get('results') or []
    return results[0] if results else None


def check_outdated_ios(
    runner: CommandRunnerProtocol,
    desired_packages: dict[str, DesiredPackage],
    discovered_records: list[dict[str, Any]],
    *,
    on_checked: Callable[[str], None] | None = None,
) -> dict[OutdatedKey, tuple[str, str]]:
    """`mas` doesn't track iOS/iPadOS App Store apps at all, so there's no bulk "what's
    outdated" tool to shell out to like the other sources -- read each declared ios
    package's real installed version (from the discovery pass already done for the
    snapshot) and compare it against the iTunes Lookup API's reported version instead."""
    outdated: dict[OutdatedKey, tuple[str, str]] = {}
    for package in desired_packages.values():
        if package.source != 'ios' or package.app_id is None:
            continue
        record = next(
            (r for r in discovered_records if r.get('source') == 'ios' and _record_satisfies_desired(r, package)),
            None,
        )
        if record is None:
            continue
        current = record.get('installed_version')
        if not current:
            continue
        info = _fetch_itunes_lookup(runner, package.app_id)
        latest = info.get('version') if info else None
        if latest and str(latest) != str(current):
            outdated[('ios', None, package.normalized_id)] = (str(current), str(latest))
    if on_checked is not None:
        on_checked('ios')
    return outdated


def collect_installed_versions(
    runner: CommandRunnerProtocol, snapshot: dict[str, Any]
) -> dict[OutdatedKey, str]:
    """Best-effort installed versions for already-current inventory rows. Fail-open per source."""
    versions: dict[OutdatedKey, str] = {}
    for record in snapshot.get('discovered_records', []):
        installed = record.get('installed_version')
        record_id = record.get('id')
        source = record.get('source')
        if not isinstance(installed, str) or not isinstance(record_id, str) or not isinstance(source, str):
            continue
        channel = record.get('channel')
        channel_s = str(channel) if isinstance(channel, str) else None
        versions[(source, channel_s, slugify(record_id))] = installed

    def _put(key: OutdatedKey, value: str | None) -> None:
        if value:
            versions[key] = value

    try:
        for name, version in _parse_brew_list_all_versions(runner.run(['brew', 'list', '--versions']).stdout).items():
            _put(('brew', 'formula', name), version)
    except Exception:
        pass
    try:
        for name, version in _parse_brew_list_all_versions(
            runner.run(['brew', 'list', '--cask', '--versions']).stdout
        ).items():
            _put(('brew', 'cask', name), version)
    except Exception:
        pass
    try:
        payload = json.loads(runner.run(['pipx', 'list', '--json']).stdout or '{}')
        for name, venv in payload.get('venvs', {}).items():
            version = venv.get('metadata', {}).get('main_package', {}).get('package_version')
            _put(('pipx', None, slugify(str(name))), str(version) if version else None)
    except Exception:
        pass
    try:
        payload = json.loads(runner.run(['npm', 'list', '-g', '--depth=0', '--json']).stdout or '{}')
        dependencies = payload.get('dependencies', {})
        if isinstance(dependencies, dict):
            for name, info in dependencies.items():
                version = info.get('version') if isinstance(info, dict) else None
                _put(('npm', None, slugify(str(name))), str(version) if version else None)
    except Exception:
        pass
    try:
        mas_re = re.compile(r'^\d+\s+(?P<name>.+)\s+\((?P<version>[^)]+)\)$')
        for line in runner.run(['mas', 'list']).stdout.splitlines():
            match = mas_re.match(line.strip())
            if match:
                _put(('mas', None, slugify(match.group('name'))), match.group('version').strip())
    except Exception:
        pass
    return versions


def _parse_brew_list_all_versions(stdout: str) -> dict[str, str]:
    versions: dict[str, str] = {}
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            versions[slugify(parts[0])] = parts[-1]
    return versions


def build_manual_update_candidates(snapshot: dict[str, Any], rows: list[dict[str, object]], *, include_current: bool = False) -> list[UpdateCandidate]:
    """Only verified release comparisons enter the normal update list.

    Execution uses the explicit manual-update/manual-updater commands; the
    generic apply path has no manual lifecycle adapter.
    """
    candidates = []
    for row in rows:
        package_id = str(row['package_id'])
        package = snapshot['desired_packages'].get(package_id)
        if package is None or package.source != 'manual' or row.get('inventory_only'):
            continue
        if row.get('status') not in ({'current', 'update_available'} if include_current else {'update_available'}):
            continue
        current, latest = row.get('installed_version'), row.get('latest_version')
        if not isinstance(current, str) or not isinstance(latest, str):
            continue
        if row.get('initiation_supported'):
            handoff = f'sysync manual-update --id {package_id} --installer-directory <directory>; review before --approve.'
        elif row.get('client_handoff_supported'):
            handoff = f'sysync manual-updater --id {package_id}; review before --approve.'
        else:
            handoff = str(row.get('next_step') or 'Use the vendor update workflow.')
        candidates.append(UpdateCandidate(
            package_id=package_id, source='manual', channel=None, app_id=None,
            current_version=current, latest_version=latest,
            display_name=str(row.get('name') or package_id),
            reason=f'{row.get("reason") or "Verified vendor release."} {handoff} Generic apply-updates skips this source.',
            changelog_url=row.get('release_url'), requires_manual_update=True,
        ))
    return candidates


def build_available_update_candidates(
    snapshot: dict[str, Any],
    outdated: dict[OutdatedKey, tuple[str, str]],
    *,
    cask_structural_risk_ids: frozenset[str] = frozenset(),
    runner: CommandRunnerProtocol | None = None,
    include_current: bool = False,
    installed_versions: dict[OutdatedKey, str] | None = None,
) -> list[UpdateCandidate]:
    desired_packages: dict[str, DesiredPackage] = snapshot['desired_packages']
    metadata: dict[str, Any] = snapshot.get('metadata', {})
    candidates: list[UpdateCandidate] = []
    for item in snapshot['report']['items']:
        if item['state'] != 'correct':
            continue
        package = desired_packages.get(str(item['id']))
        if package is None or package.source not in {'brew', 'pipx', 'npm', 'mas', 'ios', 'winget'}:
            continue
        key: OutdatedKey = (package.source, package.channel, package.normalized_id)
        hit = outdated.get(key)
        current: str | None = None
        latest: str | None = None
        if hit is not None:
            current, latest = hit
            adapter = VERSION_ADAPTERS.get(package.normalized_id)
            if adapter is not None and runner is not None:
                real_version = read_real_version(adapter, runner)
                if real_version is not None:
                    # Prefer the adapter's on-disk version over brew Caskroom bookkeeping when
                    # they diverge (common for pkg-only / self-updating casks).
                    if is_already_current(adapter, real_version, latest):
                        if not include_current:
                            continue
                        current = latest = real_version
                    else:
                        current = real_version
        elif include_current:
            current = _version_from_snapshot(snapshot, str(item['id']))
            if not current and installed_versions is not None:
                current = installed_versions.get(key)
            current = current or ''
            latest = current
        else:
            continue
        if current is None or latest is None:
            continue
        meta = metadata.get(str(item['id']))
        # `ios` packages are categorically manual -- `mas` doesn't track them, so no CLI
        # update path exists. A cask whose only installer is a raw `pkg` (no `app` bundle)
        # is structurally exposed to the same brew-bookkeeping desync as displaylink --
        # flag it manual by default too. `mas` itself is CLI-complete once
        # config/setup/sudoers is installed (absolute `sudo <mas> update <id>`).
        requires_manual_update = (
            package.source == 'ios'
            or (meta is not None and bool(meta.requires_manual_update))
            or package.normalized_id in cask_structural_risk_ids
        )
        candidates.append(
            UpdateCandidate(
                package_id=item['id'],
                source=package.source,
                channel=package.channel,
                app_id=package.app_id,
                current_version=current,
                latest_version=latest,
                display_name=item.get('display_name'),
                description=item.get('description'),
                reason=item.get('reason'),
                doc_url=item.get('doc_url'),
                changelog_url=item.get('changelog_url'),
                requires_manual_update=requires_manual_update,
            )
        )
    return sorted(candidates, key=lambda candidate: candidate.package_id)


def _manifest_descriptor_for_item(
    item: dict[str, Any],
    desired_packages: dict[str, DesiredPackage],
) -> PackageDescriptor:
    package = desired_packages.get(str(item['id']))
    if package is None:
        return PackageDescriptor(source=None)
    return PackageDescriptor(
        source=package.source,
        channel=package.channel,
        app_id=package.app_id,
        url=package.install_url,
    )


def _detected_descriptor_for_record(record: dict[str, Any]) -> PackageDescriptor:
    source = 'manual' if record['source'] == 'unmanaged' else str(record['source'])
    return PackageDescriptor(
        source=source,
        channel=str(record['channel']) if isinstance(record.get('channel'), str) else None,
        app_id=record.get('app_id') if isinstance(record.get('app_id'), int) else None,
        url=record.get('url') if isinstance(record.get('url'), str) else None,
        display_name=record.get('name') if isinstance(record.get('name'), str) else None,
        package_name=record.get('package_name') if isinstance(record.get('package_name'), str) else None,
        path=record.get('path') if isinstance(record.get('path'), str) else None,
    )


def _target_descriptor_for_record(record: dict[str, Any]) -> PackageDescriptor:
    manifest_source = _manifest_source_for_record(record)
    source = 'brew' if manifest_source == 'cask' else manifest_source
    channel = 'cask' if manifest_source == 'cask' else None
    return PackageDescriptor(
        source=source,
        channel=channel,
        app_id=record.get('app_id') if isinstance(record.get('app_id'), int) else None,
        url=record.get('url') if isinstance(record.get('url'), str) else None,
        display_name=record.get('name') if isinstance(record.get('name'), str) else None,
        package_name=record.get('package_name') if isinstance(record.get('package_name'), str) else None,
    )


def _removable_records_for_item(item: dict[str, Any], discovered_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        record
        for record in discovered_records
        if record['id'] == item['id'] and source_for_record(record).build_uninstall_action(record) is not None
    ]


def _preferred_candidate_record(records: list[dict[str, Any]]) -> dict[str, Any] | None:
    managed = [record for record in records if is_managed_record(record)]
    if managed:
        return sorted(
            managed,
            key=lambda record: source_for_record(record).sort_key(record),
        )[0]
    unmanaged = [record for record in records if record['source'] == 'unmanaged']
    if unmanaged:
        return unmanaged[0]
    if records:
        return records[0]
    return None


def _manifest_source_for_record(record: dict[str, Any]) -> str:
    return manifest_source_for_record(record)


def _wrong_managed_records(
    item: dict[str, Any],
    desired: DesiredPackage,
    discovered_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [
        record
        for record in discovered_records
        if record['id'] == desired.normalized_id
        and is_managed_record(record)
        and not _record_satisfies_desired(record, desired)
    ]


def _record_satisfies_desired(record: dict[str, Any], desired: DesiredPackage) -> bool:
    desired_source = source_for_desired_package(desired)
    if source_for_record(record) is not desired_source:
        return False
    return desired_source.record_matches(record, desired)


def _install_action_for_package(package: DesiredPackage) -> PackageAction | None:
    return source_for_desired_package(package).build_install_action(package)


def _supports_machine_resolution(package: DesiredPackage | None) -> bool:
    if package is None:
        return False
    if package.skip_reason:
        return False
    return _install_action_for_package(package) is not None


def _journal_action(
    journal: object | None,
    run_id: str | None,
    *,
    event: str,
    domain: str,
    item_id: str,
    action: str,
    outcome: str | None = None,
    error: str | None = None,
    extra: dict[str, object] | None = None,
) -> None:
    if journal is None or run_id is None:
        return
    payload: dict[str, object] = {
        'run_id': run_id,
        'event': event,
        'kind': 'apply',
        'domain': domain,
        'item_id': item_id,
        'action': action,
    }
    if outcome is not None:
        payload['outcome'] = outcome
    if error is not None:
        payload['error'] = error
    if extra:
        for key in ('source', 'channel', 'path', 'from_version', 'to_version'):
            if extra.get(key) is not None:
                payload[key] = extra[key]
    journal.append(payload)


def _version_fields(*, from_version: str | None = None, to_version: str | None = None) -> dict[str, object]:
    payload: dict[str, object] = {}
    if from_version is not None:
        payload['from_version'] = from_version
    if to_version is not None:
        payload['to_version'] = to_version
    return payload


def _version_from_snapshot(snapshot: dict[str, Any], package_id: str) -> str | None:
    for record in snapshot.get('discovered_records', []):
        if record.get('id') == package_id and isinstance(record.get('installed_version'), str):
            return str(record['installed_version'])
    return None


def _actual_to_version(
    runner: CommandRunnerProtocol, action: PackageAction | None, log_entry: dict[str, object]
) -> dict[str, object]:
    if action is None:
        return {}
    actual = read_installed_version(runner, action)
    if actual is None or actual == log_entry.get('to_version'):
        return {}
    return {'to_version': actual}


def read_installed_version(runner: CommandRunnerProtocol, action: PackageAction) -> str | None:
    """Best-effort installed version for one package. Fail-open: a missing tool or
    unreadable package must not block apply, it just omits the version from the journal."""
    try:
        if action.source == 'brew' and action.channel == 'formula':
            return _parse_brew_list_versions(
                runner.run(['brew', 'list', '--versions', action.package_id]).stdout
            )
        if action.source == 'brew' and action.channel == 'cask':
            return _parse_brew_list_versions(
                runner.run(['brew', 'list', '--cask', '--versions', action.package_id]).stdout
            )
        if action.source == 'pipx':
            return _pipx_installed_version(runner, action.package_id)
        if action.source == 'npm':
            return _npm_installed_version(runner, action.package_id)
        if action.source == 'mas' and action.app_id is not None:
            return _mas_installed_version(runner, action.app_id)
    except Exception:
        return None
    return None


def _parse_brew_list_versions(stdout: str) -> str | None:
    line = stdout.strip().splitlines()[0] if stdout.strip() else ''
    parts = line.split()
    if len(parts) < 2:
        return None
    return parts[-1]


def _pipx_installed_version(runner: CommandRunnerProtocol, package_id: str) -> str | None:
    payload = json.loads(runner.run(['pipx', 'list', '--json']).stdout)
    for name, venv in payload.get('venvs', {}).items():
        if slugify(str(name)) != slugify(package_id):
            continue
        version = venv.get('metadata', {}).get('main_package', {}).get('package_version')
        return str(version) if version else None
    return None


def _npm_installed_version(runner: CommandRunnerProtocol, package_id: str) -> str | None:
    payload = json.loads(runner.run(['npm', 'list', '-g', package_id, '--depth=0', '--json']).stdout)
    dependencies = payload.get('dependencies', {})
    if not isinstance(dependencies, dict):
        return None
    info = dependencies.get(package_id)
    if not isinstance(info, dict):
        for name, value in dependencies.items():
            if slugify(str(name)) == slugify(package_id) and isinstance(value, dict):
                info = value
                break
        else:
            return None
    version = info.get('version')
    return str(version) if version else None


def _mas_installed_version(runner: CommandRunnerProtocol, app_id: int) -> str | None:
    match_re = re.compile(rf'^{app_id}\s+.+\s+\((?P<version>[^)]+)\)$')
    for line in runner.run(['mas', 'list']).stdout.splitlines():
        match = match_re.match(line.strip())
        if match:
            return match.group('version').strip()
    return None


def _command_error_text(err: subprocess.CalledProcessError) -> str:
    # capture_output=True means CalledProcessError carries the actual command's stderr --
    # without this, a failure log entry says nothing more than "it failed", which is not
    # enough to debug a real command failure (e.g. `mas upgrade` needing App Store sign-in)
    # without re-running the same real, side-effecting command again just to see the error.
    stderr = (err.stderr or '').strip() if isinstance(err.stderr, str) else ''
    if stderr:
        return stderr
    stdout = (err.stdout or '').strip() if isinstance(err.stdout, str) else ''
    return stdout or str(err)


def _action_error_text(err: BaseException) -> str:
    if isinstance(err, subprocess.CalledProcessError):
        return _command_error_text(err)
    return f'{type(err).__name__}: {err}'


def _emit_package_progress(
    progress: PackageProgressProtocol | None,
    *,
    package_id: str,
    kind: str,
    phase: str,
    error: str | None = None,
) -> None:
    if progress is None:
        return
    payload: dict[str, object] = {'package_id': package_id, 'kind': kind, 'phase': phase}
    if error is not None:
        payload['error'] = error
    progress.on_package_action(payload)


def _manual_wait_message(candidate: UpdateCandidate) -> str:
    if candidate.source == 'mas':
        return f'waiting for you to approve the macOS authorization prompt to update {candidate.package_id}'
    if candidate.source == 'ios':
        return f'opened the App Store for you to update {candidate.package_id} -- waiting for you to click Update'
    return f'updating {candidate.package_id}; respond if macOS requests authorization'


def _update_action_for_package(package: DesiredPackage) -> PackageAction | None:
    if package.source == 'brew':
        return PackageAction(kind='update', source='brew', package_id=package.normalized_id, channel=package.channel)
    if package.source == 'pipx':
        return PackageAction(kind='update', source='pipx', package_id=package.normalized_id)
    if package.source == 'npm':
        return PackageAction(kind='update', source='npm', package_id=package.id)
    if package.source == 'mas' and package.app_id is not None:
        return PackageAction(kind='update', source='mas', package_id=package.normalized_id, app_id=package.app_id)
    if package.source == 'ios' and package.app_id is not None:
        return PackageAction(kind='update', source='ios', package_id=package.normalized_id, app_id=package.app_id)
    if package.source == 'winget':
        return PackageAction(kind='update', source='winget', package_id=package.id)
    return None


def _uninstall_actions_for_records(records: list[dict[str, Any]]) -> list[PackageAction]:
    actions: list[PackageAction] = []
    for record in records:
        action = source_for_record(record).build_uninstall_action(record)
        if action is not None:
            actions.append(action)
    return actions


def _extract_mounted_volume(mount_output: str) -> str | None:
    for line in reversed(mount_output.splitlines()):
        if '/Volumes/' not in line:
            continue
        return line.split('\t')[-1].strip()
    return None


def _find_first_app_bundle(volume: Path) -> Path | None:
    for candidate in sorted(volume.rglob('*.app')):
        if candidate.is_dir():
            return candidate
    return None
