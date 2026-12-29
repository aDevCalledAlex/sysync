from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.package_reconciler import (
    PackageReconciler,
    PackageStateDetector,
    ShellPackageManager,
    UpdateCandidate,
    _check_cask_structural_risk,
    _check_outdated_brew,
    _check_outdated_mas,
    _check_outdated_npm,
    _check_outdated_pipx,
    _check_outdated_winget,
    _extract_mounted_volume,
    _fetch_itunes_lookup,
    build_available_update_candidates,
    build_update_actions,
    build_inventory_candidates,
    build_resolution_candidates,
    build_sync_actions,
    build_undeclared_candidates,
    check_outdated_ios,
    check_outdated_packages,
    _command_error_text,
    read_installed_version,
)
from sysync.journal import JournalWriter
from sysync.package_state import CommandRunner, DesiredPackage
from sysync.manifest_editing import PackageDescriptor
from sysync.package_model import PackageAction, PackageMetadata
from sysync.version_adapters import VersionAdapter, is_already_current, read_real_version


class FakeDetector:
    def __init__(self, snapshots: list[dict[str, object]]) -> None:
        self._snapshots = snapshots
        self.calls = 0

    def current_state(self, *, on_source_checked=None) -> dict[str, object]:
        index = min(self.calls, len(self._snapshots) - 1)
        self.calls += 1
        return self._snapshots[index]


class FakeManager:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def install_brew_formula(self, package_id: str) -> None:
        self.calls.append(('install_brew_formula', package_id))

    def uninstall_brew_formula(self, package_id: str) -> None:
        self.calls.append(('uninstall_brew_formula', package_id))

    def install_brew_cask(self, package_id: str) -> None:
        self.calls.append(('install_brew_cask', package_id))

    def uninstall_brew_cask(self, package_id: str) -> None:
        self.calls.append(('uninstall_brew_cask', package_id))

    def install_pipx(self, package_id: str) -> None:
        self.calls.append(('install_pipx', package_id))

    def uninstall_pipx(self, package_id: str) -> None:
        self.calls.append(('uninstall_pipx', package_id))

    def install_npm(self, package_id: str) -> None:
        self.calls.append(('install_npm', package_id))

    def uninstall_npm(self, package_id: str) -> None:
        self.calls.append(('uninstall_npm', package_id))

    def install_mas(self, app_id: int) -> None:
        self.calls.append(('install_mas', app_id))

    def uninstall_mas(self, app_id: int) -> None:
        self.calls.append(('uninstall_mas', app_id))

    def install_winget(self, package_id: str) -> None:
        self.calls.append(('install_winget', package_id))

    def uninstall_winget(self, package_id: str) -> None:
        self.calls.append(('uninstall_winget', package_id))

    def update_brew_formula(self, package_id: str) -> None:
        self.calls.append(('update_brew_formula', package_id))

    def update_brew_cask(self, package_id: str) -> None:
        self.calls.append(('update_brew_cask', package_id))

    def update_pipx(self, package_id: str) -> None:
        self.calls.append(('update_pipx', package_id))

    def update_npm(self, package_id: str) -> None:
        self.calls.append(('update_npm', package_id))

    def update_mas(self, app_id: int) -> None:
        self.calls.append(('update_mas', app_id))

    def update_winget(self, package_id: str) -> None:
        self.calls.append(('update_winget', package_id))

    def open_ios_app_store_page(self, app_id: int) -> None:
        self.calls.append(('open_ios_app_store_page', app_id))

    def install_url(self, package_id: str, url: str) -> None:
        self.calls.append(('install_url', (package_id, url)))

    def install_script(self, package_id: str, shell: str, cmd: str) -> None:
        self.calls.append(('install_script', (package_id, shell, cmd)))

    def uninstall_manual_app(self, path: str) -> None:
        self.calls.append(('uninstall_manual_app', path))

    def has_mas_app(self, app_id: int) -> bool:
        self.calls.append(('has_mas_app', app_id))
        return True


class FakeCommandRunner(CommandRunner):
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.envs: list[dict[str, str] | None] = []

    def run(self, command: list[str], *, env: dict[str, str] | None = None):
        self.calls.append(command)
        self.envs.append(env)
        return subprocess.CompletedProcess(command, 0, stdout='', stderr='')


class FakeProgress:
    def __init__(self) -> None:
        self.actions: list[dict[str, object]] = []

    def on_package_action(self, action: dict[str, object]) -> None:
        self.actions.append(action)


class FakeResolver:
    def __init__(self, resolutions: list[dict[str, object]]) -> None:
        self._resolutions = resolutions
        self.calls: list[list[str]] = []

    def resolve(self, candidates) -> list[dict[str, object]]:
        self.calls.append([candidate.package_id for candidate in candidates])
        return self._resolutions


class FakeManifestEditor:
    def __init__(self) -> None:
        self.added: list[tuple[str, str | None]] = []
        self.moved: list[tuple[str, str | None]] = []
        self.removed: list[str] = []
        self.owners: list[tuple[str, str]] = []

    def add_candidate(self, candidate, *, manifest_source: str | None = None) -> None:
        self.added.append((candidate.package_id, manifest_source))

    def move_candidate(self, candidate, *, manifest_source: str | None = None) -> None:
        self.moved.append((candidate.package_id, manifest_source))

    def remove_candidate(self, candidate) -> None:
        self.removed.append(candidate.package_id)

    def set_owner(self, package_id: str, owner_id: str) -> None:
        self.owners.append((package_id, owner_id))


def _snapshot(
    *,
    report_items: list[dict[str, object]],
    desired_packages: dict[str, DesiredPackage],
    discovered_records: list[dict[str, object]],
) -> dict[str, object]:
    summary = {state: 0 for state in ('correct', 'missing', 'wrong_source', 'multi_source', 'undeclared', 'skipped')}
    for item in report_items:
        summary[item['state']] += 1
    return {
        'report': {'summary': summary, 'items': report_items},
        'desired_packages': desired_packages,
        'discovered_records': discovered_records,
    }


def test_build_sync_actions_uninstalls_wrong_sources_before_installing_missing_sources() -> None:
    desired = {
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
        'wezterm': DesiredPackage(id='wezterm', normalized_id='wezterm', source='brew', channel='cask'),
        'beets': DesiredPackage(id='beets', normalized_id='beets', source='pipx'),
        'ticktick-cli': DesiredPackage(id='ticktick-cli', normalized_id='ticktick-cli', source='npm'),
        'audible': DesiredPackage(id='audible', normalized_id='audible', source='mas', app_id=379693831),
        'claude': DesiredPackage(
            id='claude',
            normalized_id='claude',
            source='script',
            install_script_shell='bash',
            install_script_cmd='curl -fsSL https://claude.ai/install.sh | bash',
        ),
        'minidsp-device-console': DesiredPackage(
            id='minidsp-device-console',
            normalized_id='minidsp-device-console',
            source='url',
            install_url='https://example.com/minidsp.dmg',
        ),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'ripgrep', 'desired_source': 'brew', 'matched_sources': ['pipx'], 'state': 'wrong_source'},
            {'id': 'wezterm', 'desired_source': 'brew', 'matched_sources': [], 'state': 'missing', 'desired_channel': 'cask'},
            {'id': 'beets', 'desired_source': 'pipx', 'matched_sources': ['brew', 'pipx'], 'state': 'multi_source'},
            {'id': 'ticktick-cli', 'desired_source': 'npm', 'matched_sources': [], 'state': 'missing'},
            {'id': 'audible', 'desired_source': 'mas', 'matched_sources': [], 'state': 'missing'},
            {'id': 'claude', 'desired_source': 'script', 'matched_sources': [], 'state': 'missing'},
            {'id': 'minidsp-device-console', 'desired_source': 'url', 'matched_sources': [], 'state': 'missing'},
            {'id': 'tor-browser', 'desired_source': None, 'matched_sources': ['brew'], 'state': 'undeclared'},
            {'id': 'cooklist', 'desired_source': None, 'matched_sources': ['unmanaged'], 'state': 'undeclared'},
        ],
        desired_packages=desired,
        discovered_records=[
            {'id': 'ripgrep', 'source': 'pipx'},
            {'id': 'beets', 'source': 'brew', 'channel': 'formula', 'explicit': True},
            {'id': 'beets', 'source': 'pipx'},
            {'id': 'tor-browser', 'source': 'brew', 'channel': 'cask'},
            {'id': 'cooklist', 'source': 'unmanaged', 'kind': 'gui'},
        ],
    )

    actions = build_sync_actions(snapshot)

    assert [(action.kind, action.source, action.package_id, action.channel, action.app_id) for action in actions] == [
        ('uninstall', 'brew', 'beets', 'formula', None),
        ('uninstall', 'pipx', 'ripgrep', None, None),
        ('install', 'brew', 'wezterm', 'cask', None),
        ('install', 'brew', 'ripgrep', 'formula', None),
        ('install', 'mas', 'audible', None, 379693831),
        ('install', 'npm', 'ticktick-cli', None, None),
        ('install', 'script', 'claude', None, None),
        ('install', 'url', 'minidsp-device-console', None, None),
    ]
    assert next(action for action in actions if action.source == 'url').url == 'https://example.com/minidsp.dmg'
    claude_action = next(action for action in actions if action.source == 'script')
    assert claude_action.shell == 'bash'
    assert claude_action.cmd == 'curl -fsSL https://claude.ai/install.sh | bash'


def test_package_reconciler_sync_executes_plan_and_verify_rechecks_state() -> None:
    desired = {
        'wezterm': DesiredPackage(id='wezterm', normalized_id='wezterm', source='brew', channel='cask'),
    }
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[{'id': 'wezterm', 'desired_source': 'brew', 'matched_sources': [], 'state': 'missing'}],
                desired_packages=desired,
                discovered_records=[],
            ),
            _snapshot(
                report_items=[{'id': 'wezterm', 'desired_source': 'brew', 'matched_sources': [], 'state': 'missing'}],
                desired_packages=desired,
                discovered_records=[],
            ),
            _snapshot(
                report_items=[],
                desired_packages=desired,
                discovered_records=[],
            ),
        ]
    )
    manager = FakeManager()
    reconciler = PackageReconciler(detector=detector, manager=manager)

    assert reconciler.status()['has_drift'] is True
    assert reconciler.sync() == 0
    assert reconciler.verify()['has_drift'] is False
    assert manager.calls == [('install_brew_cask', 'wezterm')]


def test_package_reconciler_sync_installs_winget_package() -> None:
    desired = {
        'Microsoft.VisualStudioCode': DesiredPackage(
            id='Microsoft.VisualStudioCode', normalized_id='microsoft-visualstudiocode', source='winget'
        ),
    }
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[
                    {
                        'id': 'Microsoft.VisualStudioCode',
                        'desired_source': 'winget',
                        'matched_sources': [],
                        'state': 'missing',
                    }
                ],
                desired_packages=desired,
                discovered_records=[],
            ),
        ]
    )
    manager = FakeManager()
    reconciler = PackageReconciler(detector=detector, manager=manager)

    assert reconciler.sync() == 0
    assert manager.calls == [('install_winget', 'Microsoft.VisualStudioCode')]


def test_package_reconciler_reports_each_action_to_progress_observer() -> None:
    desired = {
        'wezterm': DesiredPackage(id='wezterm', normalized_id='wezterm', source='brew', channel='cask'),
    }
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[{'id': 'wezterm', 'desired_source': 'brew', 'matched_sources': [], 'state': 'missing'}],
                desired_packages=desired,
                discovered_records=[],
            ),
        ]
    )
    progress = FakeProgress()
    reconciler = PackageReconciler(detector=detector, manager=FakeManager(), progress=progress)

    assert reconciler.sync() == 0
    assert progress.actions == [
        {'kind': 'install', 'source': 'brew', 'package_id': 'wezterm', 'channel': 'cask', 'phase': 'start'},
        {'kind': 'install', 'source': 'brew', 'package_id': 'wezterm', 'channel': 'cask', 'phase': 'success'},
    ]


def test_package_reconciler_sync_supports_url_install_actions() -> None:
    desired = {
        'minidsp-device-console': DesiredPackage(
            id='minidsp-device-console',
            normalized_id='minidsp-device-console',
            source='url',
            install_url='https://example.com/minidsp.dmg',
        ),
    }
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[
                    {
                        'id': 'minidsp-device-console',
                        'desired_source': 'url',
                        'matched_sources': [],
                        'state': 'missing',
                    }
                ],
                desired_packages=desired,
                discovered_records=[],
            ),
        ]
    )
    manager = FakeManager()
    reconciler = PackageReconciler(detector=detector, manager=manager)

    assert reconciler.sync() == 0
    assert manager.calls == [('install_url', ('minidsp-device-console', 'https://example.com/minidsp.dmg'))]


def test_package_reconciler_sync_supports_script_install_actions() -> None:
    desired = {
        'claude': DesiredPackage(
            id='claude',
            normalized_id='claude',
            source='script',
            install_script_shell='bash',
            install_script_cmd='curl -fsSL https://claude.ai/install.sh | bash',
        ),
    }
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[
                    {
                        'id': 'claude',
                        'desired_source': 'script',
                        'matched_sources': [],
                        'state': 'missing',
                    }
                ],
                desired_packages=desired,
                discovered_records=[],
            ),
        ]
    )
    manager = FakeManager()
    reconciler = PackageReconciler(detector=detector, manager=manager)

    assert reconciler.sync() == 0
    assert manager.calls == [('install_script', ('claude', 'bash', 'curl -fsSL https://claude.ai/install.sh | bash'))]


def test_package_reconciler_status_exposes_action_plan() -> None:
    desired = {
        'wezterm': DesiredPackage(id='wezterm', normalized_id='wezterm', source='brew', channel='cask'),
    }
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[{'id': 'wezterm', 'desired_source': 'brew', 'matched_sources': [], 'state': 'missing'}],
                desired_packages=desired,
                discovered_records=[],
            ),
        ]
    )
    reconciler = PackageReconciler(detector=detector, manager=FakeManager())

    status = reconciler.status()

    assert status['has_drift'] is True
    assert status['actions'] == [
        {'kind': 'install', 'source': 'brew', 'package_id': 'wezterm', 'channel': 'cask'},
    ]


def test_build_undeclared_candidates_maps_current_install_source_to_manifest_source() -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'tor-browser', 'desired_source': None, 'matched_sources': ['brew'], 'state': 'undeclared'},
            {'id': 'cooklist', 'desired_source': None, 'matched_sources': ['unmanaged'], 'state': 'undeclared'},
            {'id': 'audible', 'desired_source': None, 'matched_sources': ['mas'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[
            {'id': 'tor-browser', 'source': 'brew', 'channel': 'cask'},
            {'id': 'cooklist', 'source': 'unmanaged', 'kind': 'gui', 'path': '/Applications/Cooklist.app'},
            {'id': 'audible', 'source': 'mas', 'app_id': 379693831, 'name': 'Audible: Audiobooks & Podcasts'},
        ],
    )

    candidates = build_undeclared_candidates(snapshot)

    assert [candidate.to_dict() for candidate in candidates] == [
        {
            'package_id': 'tor-browser',
            'state': 'undeclared',
            'manifest': {},
            'detected': {'source': 'brew', 'channel': 'cask'},
            'target': {'source': 'brew', 'channel': 'cask'},
            'supports_machine_resolution': False,
            'supports_uninstall': True,
            'display_name': None,
            'description': None,
            'reason': None,
            'doc_url': None,
            'changelog_url': None,
        },
        {
            'package_id': 'cooklist',
            'state': 'undeclared',
            'manifest': {},
            'detected': {'source': 'manual', 'path': '/Applications/Cooklist.app'},
            'target': {'source': 'manual'},
            'supports_machine_resolution': False,
            'supports_uninstall': True,
            'display_name': None,
            'description': None,
            'reason': None,
            'doc_url': None,
            'changelog_url': None,
        },
        {
            'package_id': 'audible',
            'state': 'undeclared',
            'manifest': {},
            'detected': {'source': 'mas', 'app_id': 379693831, 'display_name': 'Audible: Audiobooks & Podcasts'},
            'target': {'source': 'mas', 'app_id': 379693831, 'display_name': 'Audible: Audiobooks & Podcasts'},
            'supports_machine_resolution': False,
            'supports_uninstall': True,
            'display_name': 'Audible: Audiobooks & Podcasts',
            'description': None,
            'reason': None,
            'doc_url': None,
            'changelog_url': None,
        },
    ]


def test_build_undeclared_candidates_includes_unmanaged_cli_path() -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'hello', 'desired_source': None, 'matched_sources': ['unmanaged'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[
            {'id': 'hello', 'source': 'unmanaged', 'kind': 'cli', 'path': '/Users/ajp37/.local/bin/hello'},
        ],
    )

    candidates = build_undeclared_candidates(snapshot)

    assert candidates[0].detected.path == '/Users/ajp37/.local/bin/hello'
    assert candidates[0].to_dict()['detected'] == {
        'source': 'manual',
        'path': '/Users/ajp37/.local/bin/hello',
    }
    assert candidates[0].supports_uninstall is True


def test_unmanaged_source_builds_uninstall_action_for_cli_path() -> None:
    from sysync.sources.base import UnmanagedSource

    action = UnmanagedSource().build_uninstall_action(
        {'id': 'gopls', 'source': 'unmanaged', 'kind': 'cli', 'path': '/Users/ajp37/.local/bin/gopls'}
    )

    assert action is not None
    assert action.kind == 'uninstall'
    assert action.source == 'manual'
    assert action.package_id == 'gopls'
    assert action.path == '/Users/ajp37/.local/bin/gopls'


def test_unmanaged_source_build_uninstall_action_still_requires_path() -> None:
    from sysync.sources.base import UnmanagedSource

    assert (
        UnmanagedSource().build_uninstall_action({'id': 'gopls', 'source': 'unmanaged', 'kind': 'cli'}) is None
    )


def test_build_resolution_candidates_includes_wrong_source_items() -> None:
    snapshot = _snapshot(
        report_items=[
            {
                'id': 'beets',
                'desired_source': 'brew',
                'matched_sources': ['pipx'],
                'state': 'wrong_source',
                'display_name': 'beets',
            },
        ],
        desired_packages={
            'beets': DesiredPackage(id='beets', normalized_id='beets', source='brew', channel='formula'),
        },
        discovered_records=[
            {'id': 'beets', 'source': 'pipx'},
        ],
    )

    candidates = build_resolution_candidates(snapshot)

    assert [candidate.to_dict() for candidate in candidates] == [
        {
            'package_id': 'beets',
            'state': 'wrong_source',
            'manifest': {'source': 'brew', 'channel': 'formula'},
            'detected': {'source': 'pipx'},
            'target': {'source': 'pipx'},
            'supports_machine_resolution': True,
            'supports_uninstall': True,
            'display_name': 'beets',
            'description': None,
            'reason': None,
            'doc_url': None,
            'changelog_url': None,
        }
    ]


def test_shell_package_manager_installs_url_packages_on_mac(tmp_path: Path) -> None:
    class RecordingRunner(CommandRunner):
        def __init__(self, mount_output: str) -> None:
            self.mount_output = mount_output
            self.calls: list[list[str]] = []

        def run(self, command: list[str]) -> subprocess.CompletedProcess[str]:
            self.calls.append(command)
            stdout = self.mount_output if command[:2] == ['hdiutil', 'attach'] else ''
            return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')

    mounted_volume = tmp_path / 'Volumes' / 'MiniDSP'
    app_path = mounted_volume / 'MiniDSP Device Console.app'
    app_path.mkdir(parents=True)
    runner = RecordingRunner(f'/dev/disk4\tApple_HFS\t{mounted_volume.as_posix()}\n')
    manager = ShellPackageManager(runner=runner, platform='mac')

    manager.install_url('minidsp-device-console', 'https://example.com/minidsp.dmg')

    assert [command[:2] for command in runner.calls] == [
        ['curl', '-L'],
        ['hdiutil', 'attach'],
        ['cp', '-R'],
        ['hdiutil', 'detach'],
    ]
    assert runner.calls[2][2].endswith('MiniDSP Device Console.app')
    assert runner.calls[2][3] == '/Applications/'


def test_shell_package_manager_rejects_url_installs_on_unsupported_platforms() -> None:
    manager = ShellPackageManager(platform='windows')

    with pytest.raises(NotImplementedError, match='Windows'):
        manager.install_url('minidsp-device-console', 'https://example.com/minidsp.exe')


def test_shell_package_manager_uses_script_runner_for_bash_source() -> None:
    runner = FakeCommandRunner()
    manager = ShellPackageManager(runner=runner, platform='mac')

    manager.install_script('claude', 'bash', 'curl -fsSL https://claude.ai/install.sh | bash')

    assert runner.calls == [['bash', '-lc', 'curl -fsSL https://claude.ai/install.sh | bash']]
    assert runner.envs == [None]


def test_shell_package_manager_injects_solorepo_env_var_when_repo_root_given(tmp_path: Path) -> None:
    runner = FakeCommandRunner()
    manager = ShellPackageManager(runner=runner, platform='mac', repo_root=tmp_path)

    manager.install_script('photag', 'bash', '$solorepo/projects/photag/scripts/install.sh')

    assert runner.envs[0] is not None
    assert runner.envs[0]['solorepo'] == str(tmp_path)


def test_shell_package_manager_update_mas_uses_absolute_mas_path(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = FakeCommandRunner()
    manager = ShellPackageManager(runner=runner, platform='mac')
    monkeypatch.setattr('sysync.package_reconciler.shutil.which', lambda name: '/opt/homebrew/bin/mas' if name == 'mas' else None)

    manager.update_mas(12345)

    assert runner.calls == [['sudo', '/opt/homebrew/bin/mas', 'update', '12345']]


def test_shell_package_manager_moves_manual_apps_to_trash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', lambda: home)

    applications = tmp_path / 'Applications'
    applications.mkdir()
    app = applications / 'Cooklist.app'
    app.mkdir()

    manager = ShellPackageManager(platform='mac')
    manager.uninstall_manual_app(str(app))

    assert not app.exists()
    assert (home / '.Trash' / 'Cooklist.app').exists()


def test_shell_package_manager_uninstall_manual_is_noop_when_path_already_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', lambda: home)
    missing = tmp_path / 'Applications' / 'Windows App.app'

    ShellPackageManager(platform='mac').uninstall_manual_app(str(missing))

    assert not (home / '.Trash').exists() or not any((home / '.Trash').iterdir())


def test_shell_package_manager_moves_manual_cli_binaries_to_trash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', lambda: home)

    user_bin = tmp_path / '.local' / 'bin'
    user_bin.mkdir(parents=True)
    binary = user_bin / 'hello'
    binary.write_text('#!/bin/sh\necho hi\n', encoding='utf-8')
    binary.chmod(0o755)

    manager = ShellPackageManager(platform='mac')
    manager.uninstall_manual_app(str(binary))

    assert not binary.exists()
    assert (home / '.Trash' / 'hello').exists()


def test_extract_mounted_volume_returns_last_attached_volume() -> None:
    output = '/dev/disk4\tGUID_partition_scheme\n/dev/disk4s1\tApple_HFS\t/Volumes/Old\n/dev/disk5s1\tApple_HFS\t/Volumes/New\n'

    assert _extract_mounted_volume(output) == '/Volumes/New'


def test_package_reconciler_can_add_undeclared_candidates_to_manifest_before_applying() -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'cooklist', 'desired_source': None, 'matched_sources': ['unmanaged'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[
            {'id': 'cooklist', 'source': 'unmanaged', 'kind': 'gui'},
        ],
    )
    detector = FakeDetector([snapshot, _snapshot(report_items=[], desired_packages={}, discovered_records=[])])
    resolver = FakeResolver([{'package_id': 'cooklist', 'action': 'declare'}])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(
        detector=detector,
        manager=manager,
        undeclared_resolver=resolver,
        manifest_editor=manifest_editor,
    )

    assert reconciler.sync() == 0
    assert resolver.calls == [['cooklist']]
    assert manifest_editor.added == [('cooklist', None)]
    assert manifest_editor.moved == []
    assert manifest_editor.removed == []
    assert manager.calls == []


def test_package_reconciler_can_add_undeclared_candidate_with_manifest_source_override() -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'audible', 'desired_source': None, 'matched_sources': ['mas'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[
            {'id': 'audible', 'source': 'mas', 'app_id': 379693831, 'name': 'Audible: Audiobooks & Podcasts'},
        ],
    )
    detector = FakeDetector([snapshot, _snapshot(report_items=[], desired_packages={}, discovered_records=[])])
    resolver = FakeResolver([{'package_id': 'audible', 'action': 'declare', 'manifest_source': 'mas'}])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(
        detector=detector,
        manager=manager,
        undeclared_resolver=resolver,
        manifest_editor=manifest_editor,
    )

    assert reconciler.sync() == 0
    assert manifest_editor.added == [('audible', 'mas')]
    assert manifest_editor.moved == []
    assert manifest_editor.removed == []
    assert manager.calls == [('has_mas_app', 379693831)]


def test_package_reconciler_can_move_wrong_source_manifest_entry_before_applying() -> None:
    desired = {
        'beets': DesiredPackage(id='beets', normalized_id='beets', source='brew', channel='formula'),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'beets', 'desired_source': 'brew', 'matched_sources': ['pipx'], 'state': 'wrong_source'},
        ],
        desired_packages=desired,
        discovered_records=[
            {'id': 'beets', 'source': 'pipx'},
        ],
    )
    detector = FakeDetector([snapshot, _snapshot(report_items=[], desired_packages={}, discovered_records=[])])
    resolver = FakeResolver(
        [{'package_id': 'beets', 'state': 'wrong_source', 'action': 'redeclare', 'manifest_source': 'pipx'}]
    )
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(
        detector=detector,
        manager=manager,
        undeclared_resolver=resolver,
        manifest_editor=manifest_editor,
    )

    assert reconciler.sync() == 0
    assert resolver.calls == [['beets']]
    assert manifest_editor.added == []
    assert manifest_editor.moved == [('beets', 'pipx')]
    assert manifest_editor.removed == []
    assert manager.calls == []


def test_package_reconciler_can_skip_undeclared_uninstall_for_current_run() -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'stow', 'desired_source': None, 'matched_sources': ['brew'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[
            {'id': 'stow', 'source': 'brew', 'channel': 'formula', 'explicit': True},
        ],
    )
    detector = FakeDetector([snapshot, snapshot])
    resolver = FakeResolver([{'package_id': 'stow', 'action': 'skip'}])
    manager = FakeManager()
    reconciler = PackageReconciler(detector=detector, manager=manager, undeclared_resolver=resolver)

    assert reconciler.sync() == 0
    assert manager.calls == []


def test_package_reconciler_skip_resolution_keeps_undeclared_package_installed() -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'stow', 'desired_source': None, 'matched_sources': ['brew'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[
            {'id': 'stow', 'source': 'brew', 'channel': 'formula', 'explicit': True},
        ],
    )
    detector = FakeDetector([snapshot, snapshot])
    resolver = FakeResolver([{'package_id': 'stow', 'action': 'skip'}])
    manager = FakeManager()
    reconciler = PackageReconciler(detector=detector, manager=manager, undeclared_resolver=resolver)

    assert reconciler.sync() == 0
    assert resolver.calls == [['stow']]
    assert manager.calls == []


def test_package_reconciler_machine_resolution_keeps_manifest_and_updates_machine() -> None:
    desired = {
        'audible': DesiredPackage(id='audible', normalized_id='audible', source='mas', app_id=379693831),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'audible', 'desired_source': 'mas', 'matched_sources': ['unmanaged'], 'state': 'wrong_source'},
        ],
        desired_packages=desired,
        discovered_records=[
            {'id': 'audible', 'source': 'unmanaged', 'kind': 'gui', 'path': '/Applications/Audible.app'},
        ],
    )
    detector = FakeDetector([snapshot, snapshot])
    resolver = FakeResolver([{'package_id': 'audible', 'state': 'wrong_source', 'action': 'reinstall'}])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(
        detector=detector,
        manager=manager,
        undeclared_resolver=resolver,
        manifest_editor=manifest_editor,
    )

    assert reconciler.sync() == 0
    assert manifest_editor.added == []
    assert manifest_editor.moved == []
    assert manifest_editor.removed == []
    assert manager.calls == [
        ('uninstall_manual_app', '/Applications/Audible.app'),
        ('install_mas', 379693831),
    ]


def test_pending_candidates_fetches_current_state_without_side_effects() -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'cooklist', 'desired_source': None, 'matched_sources': ['unmanaged'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[
            {'id': 'cooklist', 'source': 'unmanaged', 'kind': 'gui', 'path': '/Applications/Cooklist.app'},
        ],
    )
    detector = FakeDetector([snapshot])
    manager = FakeManager()
    reconciler = PackageReconciler(detector=detector, manager=manager)

    candidates = reconciler.pending_candidates()

    assert [candidate.package_id for candidate in candidates] == ['cooklist']
    assert manager.calls == []


def test_apply_decisions_can_be_called_standalone_without_a_resolver() -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'cooklist', 'desired_source': None, 'matched_sources': ['unmanaged'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[
            {'id': 'cooklist', 'source': 'unmanaged', 'kind': 'gui', 'path': '/Applications/Cooklist.app'},
        ],
    )
    detector = FakeDetector([snapshot, _snapshot(report_items=[], desired_packages={}, discovered_records=[])])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(detector=detector, manager=manager, manifest_editor=manifest_editor)

    exit_code = reconciler.apply_decisions([{'package_id': 'cooklist', 'action': 'declare'}])

    assert exit_code == 0
    assert manifest_editor.added == [('cooklist', None)]


def test_apply_decisions_skips_a_stale_decision_for_a_no_longer_present_candidate() -> None:
    snapshot = _snapshot(report_items=[], desired_packages={}, discovered_records=[])
    detector = FakeDetector([snapshot])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(detector=detector, manager=manager, manifest_editor=manifest_editor)

    exit_code = reconciler.apply_decisions([{'package_id': 'cooklist', 'action': 'declare'}])

    assert exit_code == 0
    assert manifest_editor.added == []


def test_build_resolution_candidates_includes_missing_items() -> None:
    desired = {
        'stow': DesiredPackage(id='stow', normalized_id='stow', source='brew', channel='formula'),
    }
    snapshot = _snapshot(
        report_items=[
            {
                'id': 'stow',
                'desired_source': 'brew',
                'matched_sources': [],
                'state': 'missing',
                'display_name': 'GNU Stow',
            },
        ],
        desired_packages=desired,
        discovered_records=[],
    )

    candidates = build_resolution_candidates(snapshot)

    assert [candidate.to_dict() for candidate in candidates] == [
        {
            'package_id': 'stow',
            'state': 'missing',
            'manifest': {'source': 'brew', 'channel': 'formula'},
            'detected': {},
            'target': {'source': 'brew', 'channel': 'formula'},
            'supports_machine_resolution': False,
            'supports_uninstall': False,
            'display_name': 'GNU Stow',
            'description': None,
            'reason': None,
            'doc_url': None,
            'changelog_url': None,
        }
    ]


def test_pending_candidates_with_known_ids_includes_correct_and_drift_ids_from_one_scan() -> None:
    desired = {
        'stow': DesiredPackage(id='stow', normalized_id='stow', source='brew', channel='formula'),
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'stow', 'desired_source': 'brew', 'matched_sources': [], 'state': 'missing'},
            {
                'id': 'ripgrep',
                'desired_source': 'brew',
                'matched_sources': ['brew'],
                'state': 'correct',
                'display_name': 'ripgrep',
            },
        ],
        desired_packages=desired,
        discovered_records=[{'id': 'ripgrep', 'source': 'brew', 'channel': 'formula'}],
    )
    detector = FakeDetector([snapshot])
    reconciler = PackageReconciler(detector=detector, manager=FakeManager())

    candidates, known_ids = reconciler.pending_candidates_with_known_ids()

    assert [c.package_id for c in candidates] == ['stow']
    assert known_ids == ['ripgrep', 'stow']
    assert detector.calls == 1


def test_inventory_candidates_include_correct_rows_from_the_same_scan() -> None:
    desired = {
        'stow': DesiredPackage(id='stow', normalized_id='stow', source='brew', channel='formula'),
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'stow', 'desired_source': 'brew', 'matched_sources': [], 'state': 'missing'},
            {
                'id': 'ripgrep',
                'desired_source': 'brew',
                'matched_sources': ['brew'],
                'state': 'correct',
                'display_name': 'ripgrep',
            },
        ],
        desired_packages=desired,
        discovered_records=[{'id': 'ripgrep', 'source': 'brew', 'channel': 'formula'}],
    )
    detector = FakeDetector([snapshot])
    reconciler = PackageReconciler(detector=detector, manager=FakeManager())

    candidates, known_ids = reconciler.inventory_candidates_with_known_ids()

    assert [(c.package_id, c.state) for c in candidates] == [('stow', 'missing'), ('ripgrep', 'correct')]
    assert known_ids == ['ripgrep', 'stow']
    assert detector.calls == 1
    inventory = build_inventory_candidates(snapshot)
    assert [c.package_id for c in inventory] == ['stow', 'ripgrep']
    assert inventory[1].display_name == 'ripgrep'


def test_apply_remove_undeclares_and_uninstalls_a_correct_package() -> None:
    desired = {
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'ripgrep', 'desired_source': 'brew', 'matched_sources': ['brew'], 'state': 'correct'},
        ],
        desired_packages=desired,
        discovered_records=[{'id': 'ripgrep', 'source': 'brew', 'channel': 'formula'}],
    )
    detector = FakeDetector([snapshot])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(detector=detector, manager=manager, manifest_editor=manifest_editor)

    exit_code = reconciler.apply_decisions(
        [{'package_id': 'ripgrep', 'state': 'correct', 'action': 'remove'}]
    )

    assert exit_code == 0
    assert manifest_editor.removed == ['ripgrep']
    assert manager.calls == [('uninstall_brew_formula', 'ripgrep')]


def test_package_reconciler_can_undeclare_missing_package() -> None:
    desired = {
        'stow': DesiredPackage(id='stow', normalized_id='stow', source='brew', channel='formula'),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'stow', 'desired_source': 'brew', 'matched_sources': [], 'state': 'missing'},
        ],
        desired_packages=desired,
        discovered_records=[],
    )
    detector = FakeDetector([snapshot, _snapshot(report_items=[], desired_packages={}, discovered_records=[])])
    resolver = FakeResolver([{'package_id': 'stow', 'state': 'missing', 'action': 'undeclare'}])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(
        detector=detector,
        manager=manager,
        undeclared_resolver=resolver,
        manifest_editor=manifest_editor,
    )

    assert reconciler.sync() == 0
    assert manifest_editor.removed == ['stow']
    assert manifest_editor.added == []
    assert manifest_editor.moved == []
    assert manager.calls == []


def test_package_reconciler_installs_missing_package_when_decision_is_install() -> None:
    desired = {
        'stow': DesiredPackage(id='stow', normalized_id='stow', source='brew', channel='formula'),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'stow', 'desired_source': 'brew', 'matched_sources': [], 'state': 'missing'},
        ],
        desired_packages=desired,
        discovered_records=[],
    )
    detector = FakeDetector([snapshot, snapshot])
    resolver = FakeResolver([{'package_id': 'stow', 'state': 'missing', 'action': 'install'}])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(
        detector=detector,
        manager=manager,
        undeclared_resolver=resolver,
        manifest_editor=manifest_editor,
    )

    assert reconciler.sync() == 0
    assert manager.calls == [('install_brew_formula', 'stow')]
    assert manifest_editor.removed == []


def test_package_reconciler_skips_missing_package_when_decision_is_skip() -> None:
    desired = {
        'stow': DesiredPackage(id='stow', normalized_id='stow', source='brew', channel='formula'),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'stow', 'desired_source': 'brew', 'matched_sources': [], 'state': 'missing'},
        ],
        desired_packages=desired,
        discovered_records=[],
    )
    detector = FakeDetector([snapshot, snapshot])
    resolver = FakeResolver([{'package_id': 'stow', 'state': 'missing', 'action': 'skip'}])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(
        detector=detector,
        manager=manager,
        undeclared_resolver=resolver,
        manifest_editor=manifest_editor,
    )

    assert reconciler.sync() == 0
    assert manager.calls == []


def test_package_reconciler_can_uninstall_undeclared_package() -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'cooklist', 'desired_source': None, 'matched_sources': ['unmanaged'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[
            {'id': 'cooklist', 'source': 'unmanaged', 'kind': 'gui', 'path': '/Applications/Cooklist.app'},
        ],
    )
    detector = FakeDetector([snapshot, snapshot])
    resolver = FakeResolver([{'package_id': 'cooklist', 'action': 'uninstall'}])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(
        detector=detector,
        manager=manager,
        undeclared_resolver=resolver,
        manifest_editor=manifest_editor,
    )

    assert reconciler.sync() == 0
    assert manifest_editor.added == []
    assert manifest_editor.moved == []
    assert manifest_editor.removed == []
    assert manager.calls == [('uninstall_manual_app', '/Applications/Cooklist.app')]


def test_package_reconciler_pick_owner_writes_metadata_and_skips_action() -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'agent', 'desired_source': None, 'matched_sources': ['unmanaged'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[
            {'id': 'agent', 'source': 'unmanaged', 'kind': 'gui', 'path': '/Applications/Agent.app'},
        ],
    )
    detector = FakeDetector([snapshot, snapshot])
    resolver = FakeResolver([{'package_id': 'agent', 'action': 'pick', 'owner_id': 'cursor'}])
    manifest_editor = FakeManifestEditor()
    manager = FakeManager()
    reconciler = PackageReconciler(
        detector=detector,
        manager=manager,
        undeclared_resolver=resolver,
        manifest_editor=manifest_editor,
    )

    assert reconciler.sync() == 0
    assert manifest_editor.owners == [('agent', 'cursor')]
    assert manifest_editor.added == []
    assert manifest_editor.moved == []
    assert manifest_editor.removed == []
    assert manager.calls == []


def test_build_update_actions_only_targets_installed_managed_packages() -> None:
    desired = {
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
        'wezterm': DesiredPackage(id='wezterm', normalized_id='wezterm', source='brew', channel='cask'),
        'beets': DesiredPackage(id='beets', normalized_id='beets', source='pipx'),
        'ticktick-cli': DesiredPackage(id='ticktick-cli', normalized_id='ticktick-cli', source='npm'),
        'audible': DesiredPackage(id='audible', normalized_id='audible', source='mas', app_id=379693831),
        'claude': DesiredPackage(
            id='claude',
            normalized_id='claude',
            source='script',
            install_script_shell='bash',
            install_script_cmd='curl -fsSL https://claude.ai/install.sh | bash',
        ),
    }
    snapshot = _snapshot(
        report_items=[],
        desired_packages=desired,
        discovered_records=[
            {'id': 'ripgrep', 'source': 'brew', 'channel': 'formula', 'explicit': True},
            {'id': 'wezterm', 'source': 'brew', 'channel': 'cask'},
            {'id': 'beets', 'source': 'pipx'},
            {'id': 'ticktick-cli', 'source': 'npm', 'package_name': 'ticktick-cli'},
            {'id': 'audible', 'source': 'mas', 'app_id': 379693831},
        ],
    )

    actions = build_update_actions(snapshot)

    assert [action.to_dict() for action in actions] == [
        {'kind': 'update', 'source': 'brew', 'package_id': 'wezterm', 'channel': 'cask'},
        {'kind': 'update', 'source': 'brew', 'package_id': 'ripgrep', 'channel': 'formula'},
        {'kind': 'update', 'source': 'mas', 'package_id': 'audible', 'app_id': 379693831},
        {'kind': 'update', 'source': 'npm', 'package_id': 'ticktick-cli'},
        {'kind': 'update', 'source': 'pipx', 'package_id': 'beets'},
    ]


def test_package_reconciler_update_status_exposes_update_plan() -> None:
    desired = {
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
        'beets': DesiredPackage(id='beets', normalized_id='beets', source='pipx'),
        'ticktick-cli': DesiredPackage(id='ticktick-cli', normalized_id='ticktick-cli', source='npm'),
    }
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[],
                desired_packages=desired,
                discovered_records=[
                    {'id': 'ripgrep', 'source': 'brew', 'channel': 'formula', 'explicit': True},
                    {'id': 'beets', 'source': 'pipx'},
                    {'id': 'ticktick-cli', 'source': 'npm', 'package_name': 'ticktick-cli'},
                ],
            )
        ]
    )
    reconciler = PackageReconciler(detector=detector, manager=FakeManager())

    assert reconciler.update_status() == {
        'has_drift': True,
        'actions': [
            {'kind': 'update', 'source': 'brew', 'package_id': 'ripgrep', 'channel': 'formula'},
            {'kind': 'update', 'source': 'npm', 'package_id': 'ticktick-cli'},
            {'kind': 'update', 'source': 'pipx', 'package_id': 'beets'},
        ],
    }


def test_package_reconciler_update_executes_managed_updates() -> None:
    desired = {
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
        'wezterm': DesiredPackage(id='wezterm', normalized_id='wezterm', source='brew', channel='cask'),
        'beets': DesiredPackage(id='beets', normalized_id='beets', source='pipx'),
        'ticktick-cli': DesiredPackage(id='ticktick-cli', normalized_id='ticktick-cli', source='npm'),
        'audible': DesiredPackage(id='audible', normalized_id='audible', source='mas', app_id=379693831),
    }
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[],
                desired_packages=desired,
                discovered_records=[
                    {'id': 'ripgrep', 'source': 'brew', 'channel': 'formula', 'explicit': True},
                    {'id': 'wezterm', 'source': 'brew', 'channel': 'cask'},
                    {'id': 'beets', 'source': 'pipx'},
                    {'id': 'ticktick-cli', 'source': 'npm', 'package_name': 'ticktick-cli'},
                    {'id': 'audible', 'source': 'mas', 'app_id': 379693831},
                ],
            )
        ]
    )
    manager = FakeManager()
    progress = FakeProgress()
    reconciler = PackageReconciler(detector=detector, manager=manager, progress=progress)

    assert reconciler.update() == 0
    assert progress.actions == [
        {'kind': 'update', 'source': 'brew', 'package_id': 'wezterm', 'channel': 'cask'},
        {'kind': 'update', 'source': 'brew', 'package_id': 'ripgrep', 'channel': 'formula'},
        {'kind': 'update', 'source': 'mas', 'package_id': 'audible', 'app_id': 379693831},
        {'kind': 'update', 'source': 'npm', 'package_id': 'ticktick-cli'},
        {'kind': 'update', 'source': 'pipx', 'package_id': 'beets'},
    ]
    assert manager.calls == [
        ('update_brew_cask', 'wezterm'),
        ('update_brew_formula', 'ripgrep'),
        ('update_mas', 379693831),
        ('update_npm', 'ticktick-cli'),
        ('update_pipx', 'beets'),
    ]


def test_shell_package_manager_uses_expected_commands() -> None:
    runner = FakeCommandRunner()
    manager = ShellPackageManager(runner)

    manager.install_brew_formula('ripgrep')
    manager.uninstall_brew_cask('wezterm')
    manager.install_pipx('beets')
    manager.update_npm('ticktick-cli')
    manager.uninstall_mas(379693831)
    manager.install_winget('Microsoft.VisualStudioCode')
    manager.uninstall_winget('Discord.Discord')
    manager.update_winget('Obsidian.Obsidian')

    assert runner.calls == [
        ['brew', 'install', 'ripgrep'],
        ['brew', 'uninstall', '--cask', 'wezterm'],
        ['pipx', 'install', 'beets'],
        ['npm', 'update', '-g', 'ticktick-cli'],
        ['mas', 'uninstall', '379693831'],
        [
            'winget', 'install', '--id', 'Microsoft.VisualStudioCode', '-e',
            '--accept-package-agreements', '--accept-source-agreements', '--disable-interactivity',
        ],
        ['winget', 'uninstall', '--id', 'Discord.Discord', '-e', '--accept-source-agreements', '--disable-interactivity'],
        [
            'winget', 'upgrade', '--id', 'Obsidian.Obsidian', '-e',
            '--accept-package-agreements', '--accept-source-agreements', '--disable-interactivity',
        ],
    ]


class MappedCommandRunner(CommandRunner):
    def __init__(self, outputs: dict[tuple[str, ...], str]) -> None:
        self._outputs = outputs
        self.calls: list[list[str]] = []

    def run(self, command: list[str], *, env: dict[str, str] | None = None):
        self.calls.append(command)
        stdout = self._outputs.get(tuple(command), '')
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')


def test_check_outdated_brew_parses_formulae_and_casks() -> None:
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps(
                {
                    'formulae': [{'name': 'ripgrep', 'installed_versions': ['13.0.0'], 'current_version': '14.0.0'}],
                    'casks': [{'name': 'wezterm', 'installed_versions': ['1.0'], 'current_version': '2.0'}],
                }
            )
        }
    )

    assert _check_outdated_brew(runner) == {
        ('brew', 'formula', 'ripgrep'): ('13.0.0', '14.0.0'),
        ('brew', 'cask', 'wezterm'): ('1.0', '2.0'),
    }


def _winget_row(name: str, id_: str, version: str, available: str, source: str) -> str:
    return f'{name:<24}{id_:<30}{version:<13}{available:<13}{source}'


def test_check_outdated_winget_parses_upgrade_table_and_skips_unmanaged_rows() -> None:
    header = _winget_row('Name', 'Id', 'Version', 'Available', 'Source')
    separator = '-' * len(header)
    rows = [
        _winget_row('Visual Studio Code', 'Microsoft.VisualStudioCode', '1.90.0', '1.91.0', 'winget'),
        # No Source match -- winget can list it but can't manage it, must be skipped.
        _winget_row('Some Local Tool', 'SomeLocalTool', '2.0.0', '2.1.0', ''),
    ]
    runner = MappedCommandRunner(
        {
            ('winget', 'upgrade', '--accept-source-agreements', '--disable-interactivity'): '\n'.join(
                [header, separator, *rows]
            )
        }
    )

    assert _check_outdated_winget(runner) == {
        ('winget', None, 'microsoft-visualstudiocode'): ('1.90.0', '1.91.0'),
    }


def test_check_outdated_mas_parses_outdated_lines() -> None:
    runner = MappedCommandRunner(
        {('mas', 'outdated'): '379693831 Audible (2.0 -> 3.0)\nnot a match line\n'}
    )

    assert _check_outdated_mas(runner) == {('mas', None, 'audible'): ('2.0', '3.0')}


def test_check_outdated_npm_parses_json_even_on_nonzero_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command, text=True, capture_output=True):
        assert command[-3:] == ['outdated', '-g', '--json']
        assert Path(command[0]).name.startswith('npm')
        return subprocess.CompletedProcess(
            command, 1, stdout=json.dumps({'ticktick-cli': {'current': '1.0.0', 'latest': '1.2.0'}}), stderr=''
        )

    monkeypatch.setattr('sysync.package_reconciler.subprocess.run', fake_run)

    assert _check_outdated_npm() == {('npm', None, 'ticktick-cli'): ('1.0.0', '1.2.0')}


def test_check_outdated_npm_returns_empty_when_nothing_outdated(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command, text=True, capture_output=True):
        return subprocess.CompletedProcess(command, 0, stdout='', stderr='')

    monkeypatch.setattr('sysync.package_reconciler.subprocess.run', fake_run)

    assert _check_outdated_npm() == {}


def test_check_outdated_pipx_compares_installed_vs_pip_index_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = MappedCommandRunner(
        {
            ('pipx', 'list', '--json'): json.dumps(
                {'venvs': {'beets': {'metadata': {'main_package': {'package_version': '1.6.0'}}}}}
            )
        }
    )

    def fake_run(command, text=True, capture_output=True):
        assert command[-3:] == ['index', 'versions', 'beets']
        assert Path(command[0]).name.startswith('pip')
        return subprocess.CompletedProcess(command, 0, stdout='beets (2.0.0)\nAvailable versions: 2.0.0, 1.6.0\n', stderr='')

    monkeypatch.setattr('sysync.package_reconciler.subprocess.run', fake_run)

    assert _check_outdated_pipx(runner) == {('pipx', None, 'beets'): ('1.6.0', '2.0.0')}


def test_check_outdated_pipx_skips_when_already_latest(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = MappedCommandRunner(
        {
            ('pipx', 'list', '--json'): json.dumps(
                {'venvs': {'beets': {'metadata': {'main_package': {'package_version': '2.0.0'}}}}}
            )
        }
    )

    def fake_run(command, text=True, capture_output=True):
        return subprocess.CompletedProcess(command, 0, stdout='beets (2.0.0)\n', stderr='')

    monkeypatch.setattr('sysync.package_reconciler.subprocess.run', fake_run)

    assert _check_outdated_pipx(runner) == {}


def test_check_outdated_packages_merges_all_sources_and_tolerates_one_failing(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingBrewRunner(CommandRunner):
        def run(self, command, *, env=None):
            if command[0] == 'brew':
                raise subprocess.CalledProcessError(1, command)
            if command == ['mas', 'outdated']:
                return subprocess.CompletedProcess(command, 0, stdout='1 App (1.0 -> 2.0)\n', stderr='')
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps({'venvs': {}}), stderr='')

    def fake_run(command, text=True, capture_output=True):
        return subprocess.CompletedProcess(command, 0, stdout='', stderr='')

    monkeypatch.setattr('sysync.package_reconciler.subprocess.run', fake_run)

    checked: list[str] = []
    check = check_outdated_packages(FailingBrewRunner(), on_source_checked=checked.append)

    assert check.outdated == {('mas', None, 'app'): ('1.0', '2.0')}
    assert check.cask_structural_risk_ids == frozenset()
    assert sorted(checked) == ['brew', 'mas', 'npm', 'pipx', 'winget']


def test_check_outdated_packages_only_runs_sources_for_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    import sysync.package_reconciler as package_reconciler

    called: list[str] = []
    monkeypatch.setattr(package_reconciler, '_check_outdated_brew', lambda runner: called.append('brew') or {})
    monkeypatch.setattr(package_reconciler, '_check_outdated_mas', lambda runner: called.append('mas') or {})
    monkeypatch.setattr(package_reconciler, '_check_outdated_npm', lambda: called.append('npm') or {})
    monkeypatch.setattr(package_reconciler, '_check_outdated_pipx', lambda runner: called.append('pipx') or {})
    monkeypatch.setattr(package_reconciler, '_check_outdated_winget', lambda runner: called.append('winget') or {})

    checked: list[str] = []
    check_outdated_packages(CommandRunner(), platform='windows', on_source_checked=checked.append)

    assert sorted(called) == ['npm', 'winget']
    assert sorted(checked) == ['npm', 'winget']


def test_check_cask_structural_risk_flags_pkg_without_app_and_spares_app_casks() -> None:
    runner = MappedCommandRunner(
        {
            ('brew', 'info', '--cask', '--json=v2', 'displaylink', 'wezterm'): json.dumps(
                {
                    'casks': [
                        {
                            'token': 'displaylink',
                            'artifacts': [{'pkg': ['DisplayLink.pkg']}, {'uninstall': [{'pkgutil': 'com.displaylink'}]}],
                        },
                        {'token': 'wezterm', 'artifacts': [{'app': ['WezTerm.app']}]},
                    ]
                }
            )
        }
    )

    assert _check_cask_structural_risk(runner, ['displaylink', 'wezterm']) == frozenset({'displaylink'})


def test_check_cask_structural_risk_returns_empty_for_no_tokens() -> None:
    runner = MappedCommandRunner({})

    assert _check_cask_structural_risk(runner, []) == frozenset()
    assert runner.calls == []


def test_check_cask_structural_risk_fails_open_on_lookup_error() -> None:
    class FailingRunner(CommandRunner):
        def run(self, command, *, env=None):
            raise subprocess.CalledProcessError(1, command)

    assert _check_cask_structural_risk(FailingRunner(), ['displaylink']) == frozenset()


def test_check_outdated_packages_flags_structurally_risky_casks(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command, text=True, capture_output=True):
        return subprocess.CompletedProcess(command, 0, stdout='', stderr='')

    monkeypatch.setattr('sysync.package_reconciler.subprocess.run', fake_run)

    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps(
                {'formulae': [], 'casks': [{'name': 'displaylink', 'installed_versions': ['16.0'], 'current_version': '16.1'}]}
            ),
            ('mas', 'outdated'): '',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
            ('brew', 'info', '--cask', '--json=v2', 'displaylink'): json.dumps(
                {'casks': [{'token': 'displaylink', 'artifacts': [{'pkg': ['DisplayLink.pkg']}]}]}
            ),
        }
    )

    check = check_outdated_packages(runner)

    assert check.cask_structural_risk_ids == frozenset({'displaylink'})


def test_version_adapter_reads_pkgutil_and_app_bundle_versions() -> None:
    pkgutil_adapter = VersionAdapter(kind='pkgutil', identifier='com.displaylink.displaylinkmanagerapp')
    runner = MappedCommandRunner(
        {
            ('pkgutil', '--pkg-info', 'com.displaylink.displaylinkmanagerapp'): (
                'package-id: com.displaylink.displaylinkmanagerapp\nversion: 16.1.25\nvolume: /\n'
            )
        }
    )
    assert read_real_version(pkgutil_adapter, runner) == '16.1.25'

    app_adapter = VersionAdapter(
        kind='app_bundle', identifier='/Applications/OneDrive.app', field='CFBundleVersion'
    )
    app_runner = MappedCommandRunner(
        {
            (
                '/usr/libexec/PlistBuddy',
                '-c',
                'Print :CFBundleVersion',
                '/Applications/OneDrive.app/Contents/Info.plist',
            ): '26113.0614.0004\n'
        }
    )
    assert read_real_version(app_adapter, app_runner) == '26113.0614.0004'


def test_version_adapter_read_real_version_fails_open_on_missing_receipt() -> None:
    class FailingRunner(CommandRunner):
        def run(self, command, *, env=None):
            raise subprocess.CalledProcessError(1, command)

    adapter = VersionAdapter(kind='pkgutil', identifier='com.example.missing')
    assert read_real_version(adapter, FailingRunner()) is None


@pytest.mark.parametrize(
    ('package_id', 'real_version', 'target_version', 'expected_current'),
    [
        # Real data captured on this machine for all 8 structurally-at-risk casks.
        ('displaylink', '16.1.25', '16.1,2026-05', True),
        ('karabiner-elements', '16.0.0', '16.1.0', False),
        ('microsoft-word', '16.106.26022219', '16.110.26070318', False),
        ('microsoft-excel', '16.106.26022219', '16.110.26070318', False),
        ('nordvpn', '10.5.1', '10.6.1', False),
        ('onedrive', '26.113.614', '26.113.0614.0004', True),
        ('philips-hue-sync', '1.13.1fc83', '1.13.1.83,367fa136-d05e-4de6-8f9b-318fed481842,83', True),
        ('zoom', '7.0.5.81138', '7.1.0.83064', False),
    ],
)
def test_registered_adapters_match_real_captured_version_data(
    package_id: str, real_version: str, target_version: str, expected_current: bool
) -> None:
    from sysync.version_adapters import VERSION_ADAPTERS

    adapter = VERSION_ADAPTERS[package_id]
    assert is_already_current(adapter, real_version, target_version) is expected_current


def test_build_available_update_candidates_drops_candidate_when_adapter_proves_already_current() -> None:
    desired = {
        'displaylink': DesiredPackage(id='displaylink', normalized_id='displaylink', source='brew', channel='cask'),
    }
    snapshot = _snapshot(
        report_items=[{'id': 'displaylink', 'state': 'correct', 'reason': None, 'doc_url': None}],
        desired_packages=desired,
        discovered_records=[],
    )
    outdated = {('brew', 'cask', 'displaylink'): ('16.0', '16.1,2026-05')}
    runner = MappedCommandRunner(
        {('pkgutil', '--pkg-info', 'com.displaylink.displaylinkmanagerapp'): 'version: 16.1.25\n'}
    )

    candidates = build_available_update_candidates(
        snapshot, outdated, cask_structural_risk_ids=frozenset({'displaylink'}), runner=runner
    )

    assert candidates == []


def test_build_available_update_candidates_keeps_candidate_when_adapter_lookup_fails() -> None:
    desired = {
        'displaylink': DesiredPackage(id='displaylink', normalized_id='displaylink', source='brew', channel='cask'),
    }
    snapshot = _snapshot(
        report_items=[{'id': 'displaylink', 'state': 'correct', 'reason': None, 'doc_url': None}],
        desired_packages=desired,
        discovered_records=[],
    )
    outdated = {('brew', 'cask', 'displaylink'): ('16.0', '16.1,2026-05')}

    class FailingRunner(CommandRunner):
        def run(self, command, *, env=None):
            raise subprocess.CalledProcessError(1, command)

    candidates = build_available_update_candidates(
        snapshot, outdated, cask_structural_risk_ids=frozenset({'displaylink'}), runner=FailingRunner()
    )

    assert [c.package_id for c in candidates] == ['displaylink']
    assert candidates[0].requires_manual_update is True
    assert candidates[0].current_version == '16.0'
    assert candidates[0].to_dict()['change_level'] == '-'


def test_build_available_update_candidates_prefers_adapter_real_version_as_current() -> None:
    desired = {
        'displaylink': DesiredPackage(id='displaylink', normalized_id='displaylink', source='brew', channel='cask'),
    }
    snapshot = _snapshot(
        report_items=[{'id': 'displaylink', 'state': 'correct', 'reason': None, 'doc_url': None}],
        desired_packages=desired,
        discovered_records=[],
    )
    outdated = {('brew', 'cask', 'displaylink'): ('15.1,2026-02', '16.2')}
    runner = MappedCommandRunner(
        {('pkgutil', '--pkg-info', 'com.displaylink.displaylinkmanagerapp'): 'version: 16.1.25\n'}
    )

    candidates = build_available_update_candidates(
        snapshot, outdated, cask_structural_risk_ids=frozenset({'displaylink'}), runner=runner
    )

    assert [c.package_id for c in candidates] == ['displaylink']
    assert candidates[0].current_version == '16.1.25'
    assert candidates[0].latest_version == '16.2'
    assert candidates[0].to_dict()['change_level'] == 'minor'


def test_build_available_update_candidates_flags_structural_risk_with_no_adapter_registered() -> None:
    desired = {
        'newpkgcask': DesiredPackage(id='newpkgcask', normalized_id='newpkgcask', source='brew', channel='cask'),
    }
    snapshot = _snapshot(
        report_items=[{'id': 'newpkgcask', 'state': 'correct', 'reason': None, 'doc_url': None}],
        desired_packages=desired,
        discovered_records=[],
    )
    outdated = {('brew', 'cask', 'newpkgcask'): ('1.0', '2.0')}

    candidates = build_available_update_candidates(
        snapshot, outdated, cask_structural_risk_ids=frozenset({'newpkgcask'})
    )

    assert [c.package_id for c in candidates] == ['newpkgcask']
    assert candidates[0].requires_manual_update is True


def test_fetch_itunes_lookup_parses_first_result() -> None:
    runner = MappedCommandRunner(
        {
            ('curl', '-s', '--max-time', '5', 'https://itunes.apple.com/lookup?id=379693831'): json.dumps(
                {'results': [{'version': '4.73', 'trackId': 379693831}]}
            )
        }
    )

    assert _fetch_itunes_lookup(runner, 379693831) == {'version': '4.73', 'trackId': 379693831}


def test_fetch_itunes_lookup_fails_open_on_empty_or_bad_response() -> None:
    empty_runner = MappedCommandRunner(
        {('curl', '-s', '--max-time', '5', 'https://itunes.apple.com/lookup?id=1'): json.dumps({'results': []})}
    )
    assert _fetch_itunes_lookup(empty_runner, 1) is None

    class FailingRunner(CommandRunner):
        def run(self, command, *, env=None):
            raise subprocess.CalledProcessError(1, command)

    assert _fetch_itunes_lookup(FailingRunner(), 1) is None


def test_check_outdated_ios_detects_real_outdated_version() -> None:
    desired = {
        'audible': DesiredPackage(id='audible', normalized_id='audible', source='ios', app_id=379693831),
    }
    discovered_records = [{'id': 'audible', 'source': 'ios', 'installed_version': '4.72.2'}]
    runner = MappedCommandRunner(
        {
            ('curl', '-s', '--max-time', '5', 'https://itunes.apple.com/lookup?id=379693831'): json.dumps(
                {'results': [{'version': '4.73'}]}
            )
        }
    )

    checked: list[str] = []
    outdated = check_outdated_ios(runner, desired, discovered_records, on_checked=checked.append)

    assert outdated == {('ios', None, 'audible'): ('4.72.2', '4.73')}
    assert checked == ['ios']


def test_check_outdated_ios_reports_nothing_when_already_current() -> None:
    desired = {
        'audible': DesiredPackage(id='audible', normalized_id='audible', source='ios', app_id=379693831),
    }
    discovered_records = [{'id': 'audible', 'source': 'ios', 'installed_version': '4.73'}]
    runner = MappedCommandRunner(
        {
            ('curl', '-s', '--max-time', '5', 'https://itunes.apple.com/lookup?id=379693831'): json.dumps(
                {'results': [{'version': '4.73'}]}
            )
        }
    )

    assert check_outdated_ios(runner, desired, discovered_records) == {}


def test_check_outdated_ios_skips_undiscovered_or_unidentified_packages() -> None:
    desired = {
        'audible': DesiredPackage(id='audible', normalized_id='audible', source='ios', app_id=379693831),
        'no-app-id': DesiredPackage(id='no-app-id', normalized_id='no-app-id', source='ios'),
        'not-ios': DesiredPackage(id='not-ios', normalized_id='not-ios', source='brew', channel='formula'),
    }
    runner = MappedCommandRunner({})

    assert check_outdated_ios(runner, desired, []) == {}


def test_build_available_update_candidates_flags_ios_as_manual() -> None:
    desired = {'audible': DesiredPackage(id='audible', normalized_id='audible', source='ios', app_id=379693831)}
    snapshot = _snapshot(
        report_items=[{'id': 'audible', 'state': 'correct', 'reason': None, 'doc_url': None}],
        desired_packages=desired,
        discovered_records=[],
    )
    outdated = {('ios', None, 'audible'): ('4.72.2', '4.73')}

    candidates = build_available_update_candidates(snapshot, outdated)

    assert [c.package_id for c in candidates] == ['audible']
    assert candidates[0].requires_manual_update is True


def test_package_reconciler_apply_updates_opens_app_store_for_ios_manual_package() -> None:
    desired = {'audible': DesiredPackage(id='audible', normalized_id='audible', source='ios', app_id=379693831)}
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[{'id': 'audible', 'state': 'correct', 'reason': None, 'doc_url': None}],
                desired_packages=desired,
                discovered_records=[{'id': 'audible', 'source': 'ios', 'installed_version': '4.72.2'}],
            )
        ]
    )
    manager = FakeManager()
    log_writer = FakeUpdateLogWriter()
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps({'formulae': [], 'casks': []}),
            ('mas', 'outdated'): '',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
            ('curl', '-s', '--max-time', '5', 'https://itunes.apple.com/lookup?id=379693831'): json.dumps(
                {'results': [{'version': '4.73'}]}
            ),
        }
    )

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler = PackageReconciler(detector=detector, manager=manager, runner=runner)
        exit_code = reconciler.apply_updates(
            [{'package_id': 'audible', 'action': 'update'}], log_writer=log_writer
        )
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 0
    assert manager.calls == [('open_ios_app_store_page', 379693831)]
    assert log_writer.entries[0]['outcome'] == 'opened_app_store'


def test_build_available_update_candidates_only_includes_correct_state_with_a_real_outdated_hit() -> None:
    desired = {
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
        'wezterm': DesiredPackage(id='wezterm', normalized_id='wezterm', source='brew', channel='cask'),
        'ticktick-cli': DesiredPackage(id='ticktick-cli', normalized_id='ticktick-cli', source='npm'),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'ripgrep', 'state': 'correct', 'reason': None, 'doc_url': None},
            {'id': 'wezterm', 'state': 'correct', 'reason': None, 'doc_url': None},
            {'id': 'ticktick-cli', 'state': 'missing', 'reason': None, 'doc_url': None},
        ],
        desired_packages=desired,
        discovered_records=[],
    )
    outdated = {
        ('brew', 'formula', 'ripgrep'): ('13.0.0', '14.0.0'),
        ('npm', None, 'ticktick-cli'): ('1.0.0', '1.2.0'),
    }

    candidates = build_available_update_candidates(snapshot, outdated)

    assert [candidate.to_dict() for candidate in candidates] == [
        {
            'package_id': 'ripgrep',
            'source': 'brew',
            'channel': 'formula',
            'app_id': None,
            'current_version': '13.0.0',
            'latest_version': '14.0.0',
            'change_level': 'major',
            'display_name': None,
            'description': None,
            'reason': None,
            'doc_url': None,
            'changelog_url': None,
            'requires_manual_update': False,
        }
    ]


def test_build_available_update_candidates_include_current_adds_correct_without_outdated_hit() -> None:
    desired = {
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
        'stow': DesiredPackage(id='stow', normalized_id='stow', source='brew', channel='formula'),
    }
    snapshot = _snapshot(
        report_items=[
            {'id': 'ripgrep', 'state': 'correct', 'reason': None, 'doc_url': None},
            {'id': 'stow', 'state': 'correct', 'reason': None, 'doc_url': None},
        ],
        desired_packages=desired,
        discovered_records=[{'id': 'stow', 'source': 'brew', 'channel': 'formula', 'installed_version': '2.4.1'}],
    )
    outdated = {('brew', 'formula', 'ripgrep'): ('13.0.0', '14.0.0')}

    candidates = build_available_update_candidates(snapshot, outdated, include_current=True)

    assert [(c.package_id, c.current_version, c.latest_version) for c in candidates] == [
        ('ripgrep', '13.0.0', '14.0.0'),
        ('stow', '2.4.1', '2.4.1'),
    ]


def test_package_reconciler_pending_updates_combines_detection_and_outdated_check() -> None:
    desired = {'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula')}
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[{'id': 'ripgrep', 'state': 'correct', 'reason': None, 'doc_url': None}],
                desired_packages=desired,
                discovered_records=[],
            )
        ]
    )
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps(
                {'formulae': [{'name': 'ripgrep', 'installed_versions': ['13.0.0'], 'current_version': '14.0.0'}], 'casks': []}
            ),
            ('mas', 'outdated'): '',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
        }
    )
    reconciler = PackageReconciler(detector=detector, manager=FakeManager(), runner=runner)

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        candidates = reconciler.pending_updates()
    finally:
        reconciler_module._check_outdated_npm = original

    assert [c.package_id for c in candidates] == ['ripgrep']


def test_package_reconciler_apply_updates_skips_opted_out_packages() -> None:
    desired = {
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
        'wezterm': DesiredPackage(id='wezterm', normalized_id='wezterm', source='brew', channel='cask'),
    }
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[
                    {'id': 'ripgrep', 'state': 'correct', 'reason': None, 'doc_url': None},
                    {'id': 'wezterm', 'state': 'correct', 'reason': None, 'doc_url': None},
                ],
                desired_packages=desired,
                discovered_records=[],
            )
        ]
    )
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps(
                {
                    'formulae': [{'name': 'ripgrep', 'installed_versions': ['13.0.0'], 'current_version': '14.0.0'}],
                    'casks': [{'name': 'wezterm', 'installed_versions': ['1.0'], 'current_version': '2.0'}],
                }
            ),
            ('mas', 'outdated'): '',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
        }
    )
    manager = FakeManager()
    progress = FakeProgress()

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler = PackageReconciler(detector=detector, manager=manager, progress=progress, runner=runner)
        exit_code = reconciler.apply_updates([{'package_id': 'wezterm', 'action': 'skip'}])
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 0
    assert manager.calls == [('update_brew_formula', 'ripgrep')]
    assert [action['package_id'] for action in progress.actions] == ['ripgrep', 'ripgrep']


class FakeUpdateLogWriter:
    def __init__(self) -> None:
        self.entries: list[dict[str, object]] = []

    def append(self, entry: dict[str, object]) -> None:
        self.entries.append(entry)


def test_package_reconciler_apply_updates_logs_each_applied_package() -> None:
    desired = {'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula')}
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[{'id': 'ripgrep', 'state': 'correct', 'reason': None, 'doc_url': None}],
                desired_packages=desired,
                discovered_records=[],
            )
        ]
    )
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps(
                {'formulae': [{'name': 'ripgrep', 'installed_versions': ['13.0.0'], 'current_version': '14.0.0'}], 'casks': []}
            ),
            ('brew', 'list', '--versions', 'ripgrep'): 'ripgrep 14.1.1',
            ('mas', 'outdated'): '',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
        }
    )
    log_writer = FakeUpdateLogWriter()

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler = PackageReconciler(detector=detector, manager=FakeManager(), runner=runner)
        exit_code = reconciler.apply_updates([], log_writer=log_writer)
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 0
    assert len(log_writer.entries) == 1
    entry = log_writer.entries[0]
    assert entry['package_id'] == 'ripgrep'
    assert entry['source'] == 'brew'
    assert entry['channel'] == 'formula'
    assert entry['from_version'] == '13.0.0'
    assert entry['to_version'] == '14.1.1'
    assert entry['outcome'] == 'success'
    assert isinstance(entry['run_id'], str) and entry['run_id']
    assert isinstance(entry['timestamp'], str) and entry['timestamp']


def test_package_reconciler_apply_updates_logs_failure_and_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    desired = {
        'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula'),
        'wezterm': DesiredPackage(id='wezterm', normalized_id='wezterm', source='brew', channel='cask'),
    }
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[
                    {'id': 'ripgrep', 'state': 'correct', 'reason': None, 'doc_url': None},
                    {'id': 'wezterm', 'state': 'correct', 'reason': None, 'doc_url': None},
                ],
                desired_packages=desired,
                discovered_records=[],
            )
        ]
    )
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps(
                {
                    'formulae': [{'name': 'ripgrep', 'installed_versions': ['13.0.0'], 'current_version': '14.0.0'}],
                    'casks': [{'name': 'wezterm', 'installed_versions': ['1.0'], 'current_version': '2.0'}],
                }
            ),
            ('mas', 'outdated'): '',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
        }
    )

    class FailingManager(FakeManager):
        def update_brew_formula(self, package_id: str) -> None:
            super().update_brew_formula(package_id)
            raise subprocess.CalledProcessError(1, ['brew', 'upgrade', package_id])

    log_writer = FakeUpdateLogWriter()

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler = PackageReconciler(detector=detector, manager=FailingManager(), runner=runner)
        exit_code = reconciler.apply_updates([], log_writer=log_writer)
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 1
    assert len(log_writer.entries) == 1
    assert log_writer.entries[0]['package_id'] == 'ripgrep'
    assert log_writer.entries[0]['outcome'] == 'failure'


def test_package_reconciler_apply_updates_announces_phase_per_source_during_recheck() -> None:
    desired = {'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula')}
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[{'id': 'ripgrep', 'state': 'correct', 'reason': None, 'doc_url': None}],
                desired_packages=desired,
                discovered_records=[],
            )
        ]
    )
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps(
                {'formulae': [{'name': 'ripgrep', 'installed_versions': ['13.0.0'], 'current_version': '14.0.0'}], 'casks': []}
            ),
            ('mas', 'outdated'): '',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
        }
    )
    phases: list[str] = []

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler = PackageReconciler(detector=detector, manager=FakeManager(), runner=runner)
        exit_code = reconciler.apply_updates([], on_phase=phases.append)
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 0
    # One phase announcement for the snapshot-scan pass and one per outdated-check source --
    # this is exactly the dead-air window ("waiting for apply to start") that used to have
    # no progress at all between the initial phase and the first per-package action.
    assert any(phase.startswith('checking') for phase in phases)
    assert len(phases) >= 1


def test_build_available_update_candidates_surfaces_requires_manual_update() -> None:
    desired = {'displaylink': DesiredPackage(id='displaylink', normalized_id='displaylink', source='brew', channel='cask')}
    snapshot = {
        'report': {
            'summary': {'correct': 1},
            'items': [{'id': 'displaylink', 'state': 'correct', 'reason': None, 'doc_url': None}],
        },
        'desired_packages': desired,
        'discovered_records': [],
        'metadata': {'displaylink': PackageMetadata(package_id='displaylink', requires_manual_update=True)},
    }
    outdated = {('brew', 'cask', 'displaylink'): ('15.1', '16.1')}

    candidates = build_available_update_candidates(snapshot, outdated)

    assert len(candidates) == 1
    assert candidates[0].requires_manual_update is True


def _manual_update_snapshot() -> dict[str, object]:
    desired = {'displaylink': DesiredPackage(id='displaylink', normalized_id='displaylink', source='brew', channel='cask')}
    return {
        'report': {
            'summary': {'correct': 1},
            'items': [{'id': 'displaylink', 'state': 'correct', 'reason': None, 'doc_url': None}],
        },
        'desired_packages': desired,
        'discovered_records': [],
        'metadata': {'displaylink': PackageMetadata(package_id='displaylink', requires_manual_update=True)},
    }


def _manual_update_reconciler(manager: FakeManager, log_writer) -> PackageReconciler:
    detector = FakeDetector([_manual_update_snapshot()])
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps(
                {'formulae': [], 'casks': [{'name': 'displaylink', 'installed_versions': ['15.1'], 'current_version': '16.1'}]}
            ),
            ('mas', 'outdated'): '',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
        }
    )
    return PackageReconciler(detector=detector, manager=manager, runner=runner), runner


def test_package_reconciler_apply_updates_skips_manual_package_by_default() -> None:
    manager = FakeManager()
    log_writer = FakeUpdateLogWriter()

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler, _ = _manual_update_reconciler(manager, log_writer)
        exit_code = reconciler.apply_updates([], log_writer=log_writer)
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 0
    assert manager.calls == []
    assert log_writer.entries == [
        {
            'run_id': log_writer.entries[0]['run_id'],
            'timestamp': log_writer.entries[0]['timestamp'],
            'package_id': 'displaylink',
            'source': 'brew',
            'channel': 'cask',
            'app_id': None,
            'from_version': '15.1',
            'to_version': '16.1',
            'outcome': 'skipped_manual',
        }
    ]


def test_package_reconciler_apply_updates_includes_manual_package_via_include_manual_ids() -> None:
    manager = FakeManager()
    log_writer = FakeUpdateLogWriter()

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler, _ = _manual_update_reconciler(manager, log_writer)
        exit_code = reconciler.apply_updates([], log_writer=log_writer, include_manual_ids=frozenset({'displaylink'}))
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 0
    # The same path any other package uses (brew upgrade --cask), not a bypass -- a bypass
    # (e.g. raw `brew fetch` + `open` on the .pkg) leaves brew's own bookkeeping thinking the
    # old version is still installed even after a real, successful manual install.
    assert manager.calls == [('update_brew_cask', 'displaylink')]
    assert log_writer.entries[0]['outcome'] == 'success'


def test_package_reconciler_apply_updates_includes_manual_package_via_staged_update_decision() -> None:
    manager = FakeManager()
    log_writer = FakeUpdateLogWriter()

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler, _ = _manual_update_reconciler(manager, log_writer)
        exit_code = reconciler.apply_updates(
            [{'package_id': 'displaylink', 'action': 'update'}], log_writer=log_writer
        )
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 0
    assert manager.calls == [('update_brew_cask', 'displaylink')]
    assert log_writer.entries[0]['outcome'] == 'success'


def test_command_error_text_prefers_stderr() -> None:
    err = subprocess.CalledProcessError(1, ['mas', 'update', '123'], output='stdout stuff', stderr='Requires root privileges to update apps')

    assert _command_error_text(err) == 'Requires root privileges to update apps'


def test_command_error_text_falls_back_to_stdout_then_repr() -> None:
    err_with_stdout = subprocess.CalledProcessError(1, ['x'], output='only stdout', stderr='')
    assert _command_error_text(err_with_stdout) == 'only stdout'

    err_bare = subprocess.CalledProcessError(1, ['x'])
    assert _command_error_text(err_bare) == str(err_bare)


def test_build_available_update_candidates_does_not_flag_mas_as_manual_by_default() -> None:
    desired = {'audible': DesiredPackage(id='audible', normalized_id='audible', source='mas', app_id=379693831)}
    snapshot = {
        'report': {
            'summary': {'correct': 1},
            'items': [{'id': 'audible', 'state': 'correct', 'reason': None, 'doc_url': None}],
        },
        'desired_packages': desired,
        'discovered_records': [],
        'metadata': {},
    }
    outdated = {('mas', None, 'audible'): ('1.0', '2.0')}

    candidates = build_available_update_candidates(snapshot, outdated)

    assert len(candidates) == 1
    assert candidates[0].requires_manual_update is False


def test_build_available_update_candidates_flags_ios_as_manual_even_without_metadata() -> None:
    desired = {'audible': DesiredPackage(id='audible', normalized_id='audible', source='ios', app_id=379693831)}
    snapshot = {
        'report': {
            'summary': {'correct': 1},
            'items': [{'id': 'audible', 'state': 'correct', 'reason': None, 'doc_url': None}],
        },
        'desired_packages': desired,
        'discovered_records': [],
        'metadata': {},
    }
    outdated = {('ios', None, 'audible'): ('1.0', '2.0')}

    candidates = build_available_update_candidates(snapshot, outdated)

    assert len(candidates) == 1
    assert candidates[0].requires_manual_update is True


def test_package_reconciler_apply_updates_logs_error_text_on_failure() -> None:
    class FailingManager(FakeManager):
        def update_brew_formula(self, package_id: str) -> None:
            super().update_brew_formula(package_id)
            raise subprocess.CalledProcessError(1, ['brew', 'upgrade', package_id], stderr='some real brew error')

    desired = {'ripgrep': DesiredPackage(id='ripgrep', normalized_id='ripgrep', source='brew', channel='formula')}
    detector = FakeDetector(
        [
            _snapshot(
                report_items=[{'id': 'ripgrep', 'state': 'correct', 'reason': None, 'doc_url': None}],
                desired_packages=desired,
                discovered_records=[],
            )
        ]
    )
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps(
                {'formulae': [{'name': 'ripgrep', 'installed_versions': ['13.0.0'], 'current_version': '14.0.0'}], 'casks': []}
            ),
            ('mas', 'outdated'): '',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
        }
    )
    log_writer = FakeUpdateLogWriter()
    progress = FakeProgress()

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler = PackageReconciler(detector=detector, manager=FailingManager(), progress=progress, runner=runner)
        exit_code = reconciler.apply_updates([], log_writer=log_writer)
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 1
    assert log_writer.entries[0]['outcome'] == 'failure'
    assert log_writer.entries[0]['error'] == 'some real brew error'
    assert progress.actions[-1]['error'] == 'some real brew error'


def _mas_manual_update_snapshot() -> dict[str, object]:
    desired = {'audible': DesiredPackage(id='audible', normalized_id='audible', source='mas', app_id=379693831)}
    return {
        'report': {
            'summary': {'correct': 1},
            'items': [{'id': 'audible', 'state': 'correct', 'reason': None, 'doc_url': None}],
        },
        'desired_packages': desired,
        'discovered_records': [],
        'metadata': {},
    }


def test_package_reconciler_apply_updates_runs_real_mas_update_for_manual_package() -> None:
    manager = FakeManager()
    log_writer = FakeUpdateLogWriter()
    detector = FakeDetector([_mas_manual_update_snapshot()])
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps({'formulae': [], 'casks': []}),
            ('mas', 'outdated'): '379693831 Audible (1.0 -> 2.0)',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
        }
    )

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler = PackageReconciler(detector=detector, manager=manager, runner=runner)
        exit_code = reconciler.apply_updates(
            [{'package_id': 'audible', 'action': 'update'}], log_writer=log_writer
        )
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 0
    assert manager.calls == [('update_mas', 379693831)]
    assert log_writer.entries[0]['outcome'] == 'success'


def test_package_reconciler_apply_updates_captures_real_error_for_failed_mas_update() -> None:
    class FailingMasManager(FakeManager):
        def update_mas(self, app_id: int) -> None:
            raise subprocess.CalledProcessError(1, ['sudo', 'mas', 'update', str(app_id)], stderr='some real mas error')

    manager = FailingMasManager()
    log_writer = FakeUpdateLogWriter()
    progress = FakeProgress()
    detector = FakeDetector([_mas_manual_update_snapshot()])
    runner = MappedCommandRunner(
        {
            ('brew', 'outdated', '--json=v2'): json.dumps({'formulae': [], 'casks': []}),
            ('mas', 'outdated'): '379693831 Audible (1.0 -> 2.0)',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
        }
    )

    import sysync.package_reconciler as reconciler_module

    original = reconciler_module._check_outdated_npm
    reconciler_module._check_outdated_npm = lambda: {}
    try:
        reconciler = PackageReconciler(detector=detector, manager=manager, progress=progress, runner=runner)
        exit_code = reconciler.apply_updates(
            [{'package_id': 'audible', 'action': 'update'}], log_writer=log_writer
        )
    finally:
        reconciler_module._check_outdated_npm = original

    assert exit_code == 1
    assert log_writer.entries[0]['outcome'] == 'failure'
    assert log_writer.entries[0]['error'] == 'some real mas error'
    assert progress.actions[-1]['error'] == 'some real mas error'


def test_apply_decisions_journals_uninstall_failure_with_stderr(tmp_path: Path) -> None:
    snapshot = _snapshot(
        report_items=[
            {'id': 'windows-app', 'desired_source': None, 'matched_sources': ['brew'], 'state': 'undeclared'},
        ],
        desired_packages={},
        discovered_records=[{'id': 'windows-app', 'source': 'brew', 'channel': 'cask'}],
    )

    class FailingManager(FakeManager):
        def uninstall_brew_cask(self, package_id: str) -> None:
            super().uninstall_brew_cask(package_id)
            raise subprocess.CalledProcessError(
                1, ['brew', 'uninstall', '--cask', package_id], stderr='Error: Cask windows-app is not installed.'
            )

    journal = JournalWriter(path=tmp_path / 'journal.jsonl')
    runner = MappedCommandRunner({('brew', 'list', '--cask', '--versions', 'windows-app'): 'windows-app 11.3.8'})
    reconciler = PackageReconciler(
        detector=FakeDetector([snapshot, snapshot]), manager=FailingManager(), runner=runner
    )

    exit_code = reconciler.apply_decisions(
        [{'package_id': 'windows-app', 'state': 'undeclared', 'action': 'uninstall'}],
        journal=journal,
        run_id='apply1',
    )

    assert exit_code == 1
    events = journal.read_all()
    assert [event['event'] for event in events] == ['action_started', 'action_finished']
    assert events[1]['outcome'] == 'failure'
    assert events[1]['error'] == 'Error: Cask windows-app is not installed.'
    assert events[1]['item_id'] == 'windows-app'
    assert events[1]['from_version'] == '11.3.8'


def test_apply_decisions_journals_non_subprocess_errors(tmp_path: Path) -> None:
    snapshot = _snapshot(
        report_items=[
            {
                'id': 'windows-app',
                'desired_source': None,
                'matched_sources': ['unmanaged'],
                'state': 'undeclared',
            },
        ],
        desired_packages={},
        discovered_records=[
            {
                'id': 'windows-app',
                'source': 'unmanaged',
                'kind': 'gui',
                'path': '/Applications/Windows App.app',
            },
        ],
    )

    class FailingManager(FakeManager):
        def uninstall_manual_app(self, path: str) -> None:
            raise FileNotFoundError(2, 'No such file or directory', path)

    journal = JournalWriter(path=tmp_path / 'journal.jsonl')
    progress = FakeProgress()
    reconciler = PackageReconciler(
        detector=FakeDetector([snapshot, snapshot]),
        manager=FailingManager(),
        progress=progress,
    )

    exit_code = reconciler.apply_decisions(
        [{'package_id': 'windows-app', 'state': 'undeclared', 'action': 'uninstall'}],
        journal=journal,
        run_id='apply2',
    )

    assert exit_code == 1
    events = journal.read_all()
    assert events[-1]['outcome'] == 'failure'
    assert 'FileNotFoundError' in events[-1]['error']
    assert progress.actions[-1]['phase'] == 'failure'


def test_read_installed_version_parses_brew_cask_pipx_npm_and_mas() -> None:
    runner = MappedCommandRunner(
        {
            ('brew', 'list', '--versions', 'ripgrep'): 'ripgrep 14.1.1',
            ('brew', 'list', '--cask', '--versions', 'windows-app'): 'windows-app 11.3.8',
            ('pipx', 'list', '--json'): json.dumps(
                {'venvs': {'beets': {'metadata': {'main_package': {'package_version': '2.12.0'}}}}}
            ),
            ('npm', 'list', '-g', 'ticktick-cli', '--depth=0', '--json'): json.dumps(
                {'dependencies': {'ticktick-cli': {'version': '1.2.3'}}}
            ),
            ('mas', 'list'): '1447330651 Copilot (3.0.1)\n',
        }
    )

    assert read_installed_version(runner, PackageAction(kind='uninstall', source='brew', package_id='ripgrep', channel='formula')) == '14.1.1'
    assert read_installed_version(runner, PackageAction(kind='uninstall', source='brew', package_id='windows-app', channel='cask')) == '11.3.8'
    assert read_installed_version(runner, PackageAction(kind='uninstall', source='pipx', package_id='beets')) == '2.12.0'
    assert read_installed_version(runner, PackageAction(kind='uninstall', source='npm', package_id='ticktick-cli')) == '1.2.3'
    assert read_installed_version(runner, PackageAction(kind='uninstall', source='mas', package_id='copilot', app_id=1447330651)) == '3.0.1'


def test_apply_decisions_journals_uninstall_from_version_and_install_to_version(tmp_path: Path) -> None:
    desired = {
        'unnaturalscrollwheels': DesiredPackage(
            id='unnaturalscrollwheels', normalized_id='unnaturalscrollwheels', source='brew', channel='cask'
        ),
    }
    snapshot = _snapshot(
        report_items=[
            {
                'id': 'unnaturalscrollwheels',
                'desired_source': 'brew',
                'matched_sources': [],
                'state': 'missing',
            },
            {'id': 'windows-app', 'desired_source': None, 'matched_sources': ['brew'], 'state': 'undeclared'},
        ],
        desired_packages=desired,
        discovered_records=[{'id': 'windows-app', 'source': 'brew', 'channel': 'cask'}],
    )
    runner = MappedCommandRunner(
        {
            ('brew', 'list', '--cask', '--versions', 'windows-app'): 'windows-app 11.3.8',
            ('brew', 'list', '--cask', '--versions', 'unnaturalscrollwheels'): 'unnaturalscrollwheels 1.4.0',
        }
    )
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')
    reconciler = PackageReconciler(
        detector=FakeDetector([snapshot, snapshot]), manager=FakeManager(), runner=runner
    )

    exit_code = reconciler.apply_decisions(
        [
            {'package_id': 'windows-app', 'state': 'undeclared', 'action': 'uninstall'},
            {'package_id': 'unnaturalscrollwheels', 'state': 'missing', 'action': 'install'},
        ],
        journal=journal,
        run_id='apply2',
    )

    assert exit_code == 0
    events = [event for event in journal.read_all() if event['event'] == 'action_finished']
    by_id = {event['item_id']: event for event in events}
    assert by_id['windows-app']['from_version'] == '11.3.8'
    assert 'to_version' not in by_id['windows-app']
    assert by_id['unnaturalscrollwheels']['to_version'] == '1.4.0'
    assert 'from_version' not in by_id['unnaturalscrollwheels']
