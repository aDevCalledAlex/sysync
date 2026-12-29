from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.configure_reconciler import ConfigureReconciler, ShellCommandExecutor, _topological_order


class FakeLoader:
    def __init__(self, manifest: dict[str, dict[str, object]]) -> None:
        self._manifest = manifest

    def load(self) -> dict[str, dict[str, object]]:
        return self._manifest


class FakeExecutor:
    def __init__(self, responses: dict[str, list[int]] | None = None) -> None:
        self._responses = {command: list(values) for command, values in (responses or {}).items()}
        self.calls: list[tuple[str, bool]] = []

    def run(self, command: str, *, quiet: bool = False) -> int:
        self.calls.append((command, quiet))
        values = self._responses.get(command)
        if not values:
            return 0
        return values.pop(0)


class FakeProgress:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.skipped: list[tuple[str, str]] = []

    def on_config_task(self, task_name: str, command: str) -> None:
        self.events.append((task_name, command))

    def on_config_task_skipped(self, task_name: str, reason: str) -> None:
        self.skipped.append((task_name, reason))


def test_topological_order_respects_dependencies() -> None:
    manifest = {
        'fish': {'deps': ['sym'], 'run': ['setup fish'], 'verify': ['test fish']},
        'sym': {'run': ['run sym'], 'verify': 'always'},
        'gh': {'deps': ['sym'], 'run': ['auth gh'], 'verify': ['test gh']},
    }

    assert _topological_order(manifest) == ['sym', 'fish', 'gh']


def test_status_only_counts_automatable_drift_not_checklist_only_tasks() -> None:
    manifest = {
        'firefox': {'checklist': ['login']},
        'sym': {'run': ['run sym'], 'verify': 'always'},
        'gh': {'run': ['auth gh'], 'verify': ['gh auth status']},
    }
    executor = FakeExecutor({'gh auth status': [0]})
    reconciler = ConfigureReconciler(loader=FakeLoader(manifest), executor=executor)

    status = reconciler.status()

    assert status['has_drift'] is True
    assert status['tasks'] == [
        {'name': 'firefox', 'needs_run': False, 'has_checklist': True},
        {'name': 'sym', 'needs_run': True, 'has_checklist': False},
        {'name': 'gh', 'needs_run': False, 'has_checklist': False},
    ]
    assert executor.calls == [('gh auth status', True)]


def test_sync_runs_only_needed_automation_in_dependency_order() -> None:
    manifest = {
        'firefox': {'checklist': ['login']},
        'sym': {'run': ['run sym'], 'verify': 'always'},
        'fish': {'deps': ['sym'], 'run': ['setup fish'], 'verify': ['test fish']},
        'gh': {'deps': ['sym'], 'run': ['auth gh'], 'verify': ['gh auth status']},
    }
    executor = FakeExecutor(
        {
            'test fish': [1],
            'gh auth status': [0],
        }
    )
    reconciler = ConfigureReconciler(loader=FakeLoader(manifest), executor=executor)

    assert reconciler.sync() == 0
    assert executor.calls == [
        ('test fish', True),
        ('gh auth status', True),
        ('run sym', False),
        ('setup fish', False),
    ]


def test_sync_skips_auto_apply_false_tasks_by_default() -> None:
    manifest = {
        'dockutil': {'run': ['manage_dock.py'], 'verify': 'always', 'auto_apply': False},
        'sym': {'run': ['run sym'], 'verify': 'always'},
    }
    executor = FakeExecutor()
    reconciler = ConfigureReconciler(loader=FakeLoader(manifest), executor=executor)

    assert reconciler.sync() == 0

    assert executor.calls == [('run sym', False)]


def test_sync_runs_auto_apply_false_task_when_explicitly_included() -> None:
    manifest = {
        'dockutil': {'run': ['manage_dock.py'], 'verify': 'always', 'auto_apply': False},
        'sym': {'run': ['run sym'], 'verify': 'always'},
    }
    executor = FakeExecutor()
    reconciler = ConfigureReconciler(loader=FakeLoader(manifest), executor=executor)

    assert reconciler.sync(include=frozenset({'dockutil'})) == 0

    assert executor.calls == [('manage_dock.py', False), ('run sym', False)]


def test_sync_skips_sudo_tasks_when_skip_sudo_is_set_and_reports_them() -> None:
    manifest = {
        'tailscale': {'run': ['sudo brew services start tailscale', 'tailscale up'], 'verify': 'always'},
        'sym': {'run': ['run sym'], 'verify': 'always'},
    }
    executor = FakeExecutor()
    progress = FakeProgress()
    reconciler = ConfigureReconciler(loader=FakeLoader(manifest), executor=executor, progress=progress)

    assert reconciler.sync(skip_sudo=True) == 0

    assert executor.calls == [('run sym', False)]
    assert progress.skipped == [('tailscale', 'requires sudo')]


def test_sync_does_not_skip_sudo_tasks_by_default() -> None:
    manifest = {
        'tailscale': {'run': ['sudo brew services start tailscale'], 'verify': 'always'},
    }
    executor = FakeExecutor()
    reconciler = ConfigureReconciler(loader=FakeLoader(manifest), executor=executor)

    assert reconciler.sync() == 0

    assert executor.calls == [('sudo brew services start tailscale', False)]


def test_sudo_detection_does_not_false_positive_on_substrings() -> None:
    manifest = {
        'pseudo-task': {'run': ['echo pseudocode'], 'verify': 'always'},
    }
    executor = FakeExecutor()
    reconciler = ConfigureReconciler(loader=FakeLoader(manifest), executor=executor)

    assert reconciler.sync(skip_sudo=True) == 0

    assert executor.calls == [('echo pseudocode', False)]


def test_status_still_reports_drift_for_auto_apply_false_tasks() -> None:
    manifest = {
        'dockutil': {'run': ['manage_dock.py'], 'verify': 'always', 'auto_apply': False},
    }
    reconciler = ConfigureReconciler(loader=FakeLoader(manifest), executor=FakeExecutor())

    status = reconciler.status()

    assert status['has_drift'] is True
    assert status['tasks'] == [{'name': 'dockutil', 'needs_run': True, 'has_checklist': False}]


def test_sync_stops_on_first_failing_automation_command() -> None:
    manifest = {
        'sym': {'run': ['run sym'], 'verify': 'always'},
        'fish': {'deps': ['sym'], 'run': ['setup fish'], 'verify': ['test fish']},
    }
    executor = FakeExecutor({'test fish': [1], 'run sym': [17]})
    reconciler = ConfigureReconciler(loader=FakeLoader(manifest), executor=executor)

    assert reconciler.sync() == 17
    assert executor.calls == [('test fish', True), ('run sym', False)]


def test_sync_reports_each_config_task_to_progress_observer() -> None:
    manifest = {
        'sym': {'run': ['run sym'], 'verify': 'always'},
        'fish': {'deps': ['sym'], 'run': ['setup fish'], 'verify': ['test fish']},
    }
    progress = FakeProgress()
    reconciler = ConfigureReconciler(
        loader=FakeLoader(manifest),
        executor=FakeExecutor({'test fish': [1]}),
        progress=progress,
    )

    assert reconciler.sync() == 0
    assert progress.events == [('sym', 'run sym'), ('fish', 'setup fish')]


def test_verify_rechecks_current_status() -> None:
    manifest = {
        'gh': {'run': ['auth gh'], 'verify': ['gh auth status']},
    }
    executor = FakeExecutor({'gh auth status': [1, 0]})
    reconciler = ConfigureReconciler(loader=FakeLoader(manifest), executor=executor)

    assert reconciler.status()['has_drift'] is True
    assert reconciler.verify()['has_drift'] is False
    assert executor.calls == [('gh auth status', True), ('gh auth status', True)]


def test_shell_command_executor_defaults_to_bash() -> None:
    executor = ShellCommandExecutor(repo_root=Path('/repo'))

    assert executor._command_for('echo hi') == ['bash', '-lc', 'echo hi']


def test_shell_command_executor_does_not_leak_callers_virtual_env(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_env: dict[str, str] = {}

    def fake_run(command: list[str], *, env: dict[str, str], **_: object) -> subprocess.CompletedProcess[bytes]:
        captured_env.update(env)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setenv('VIRTUAL_ENV', '/repo/projects/sysync/.venv')
    monkeypatch.setattr('sysync.configure_reconciler.subprocess.run', fake_run)

    executor = ShellCommandExecutor(repo_root=Path('/repo'))

    assert executor.run('uv run --project /repo/config/bin python task.py') == 0
    assert 'VIRTUAL_ENV' not in captured_env
    assert captured_env['solorepo'] == str(Path('/repo'))


def test_shell_command_executor_uses_pwsh_when_configured() -> None:
    executor = ShellCommandExecutor(repo_root=Path('/repo'), shell='pwsh')

    assert executor._command_for('Write-Host hi') == ['pwsh', '-NoProfile', '-Command', 'Write-Host hi']


def test_shell_command_executor_uses_windows_powershell_when_configured() -> None:
    executor = ShellCommandExecutor(repo_root=Path('/repo'), shell='powershell')

    assert executor._command_for('Write-Host hi') == ['powershell', '-NoProfile', '-Command', 'Write-Host hi']
