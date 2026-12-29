from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Protocol

from sysync.configure_manifest import default_configure_manifest_path, load_configure_manifest
from sysync.profiles import SetupProfile

_SUDO_PATTERN = re.compile(r'(^|[\s;&|])sudo([\s;&|]|$)')


def _requires_sudo(commands: list[str]) -> bool:
    return any(_SUDO_PATTERN.search(command) for command in commands)


class CommandExecutorProtocol(Protocol):
    def run(self, command: str, *, quiet: bool = False) -> int: ...


class ConfigureManifestLoaderProtocol(Protocol):
    def load(self) -> dict[str, dict[str, Any]]: ...


class ConfigureProgressProtocol(Protocol):
    def on_config_task(self, task_name: str, command: str) -> None: ...
    def on_config_task_skipped(self, task_name: str, reason: str) -> None: ...


class ShellCommandExecutor:
    def __init__(self, *, repo_root: Path, shell: str = 'bash') -> None:
        self._repo_root = repo_root
        self._shell = shell

    def run(self, command: str, *, quiet: bool = False) -> int:
        env = dict(os.environ)
        # `sysync` itself normally runs under `uv run`, which sets VIRTUAL_ENV to
        # sysync's project environment. Configure tasks are independent commands
        # (and may select their own uv project), so do not leak that environment
        # selection across this process boundary.
        env.pop('VIRTUAL_ENV', None)
        env['solorepo'] = str(self._repo_root)
        completed = subprocess.run(
            self._command_for(command),
            cwd=self._repo_root,
            env=env,
            capture_output=quiet,
            check=False,
        )
        return completed.returncode

    def _command_for(self, command: str) -> list[str]:
        if self._shell in {'powershell', 'pwsh'}:
            executable = 'pwsh' if self._shell == 'pwsh' else 'powershell'
            return [executable, '-NoProfile', '-Command', command]
        return ['bash', '-lc', command]


class FileConfigureManifestLoader:
    def __init__(self, *, config_root: Path, profile: SetupProfile) -> None:
        self._config_root = config_root
        self._profile = profile

    def load(self) -> dict[str, dict[str, Any]]:
        return load_configure_manifest(default_configure_manifest_path(self._config_root, profile_name=self._profile.name))


@dataclass(frozen=True)
class ConfigureTaskStatus:
    name: str
    needs_run: bool
    has_checklist: bool


class ConfigureReconciler:
    def __init__(
        self,
        *,
        loader: ConfigureManifestLoaderProtocol,
        executor: CommandExecutorProtocol,
        progress: ConfigureProgressProtocol | None = None,
    ) -> None:
        self._loader = loader
        self._executor = executor
        self._progress = progress

    def status(self) -> dict[str, object]:
        manifest = self._loader.load()
        task_statuses = _evaluate_task_statuses(manifest, self._executor)
        return {
            'has_drift': any(task.needs_run for task in task_statuses),
            'tasks': [
                {'name': task.name, 'needs_run': task.needs_run, 'has_checklist': task.has_checklist}
                for task in task_statuses
            ],
        }

    def sync(
        self,
        *,
        include: frozenset[str] = frozenset(),
        skip_sudo: bool = False,
        journal: object | None = None,
        run_id: str | None = None,
    ) -> int:
        manifest = self._loader.load()
        task_statuses = {task.name: task for task in _evaluate_task_statuses(manifest, self._executor)}

        for task_name in _topological_order(manifest):
            task = manifest[task_name]
            if 'run' not in task:
                continue
            if not task_statuses[task_name].needs_run:
                continue
            if not task.get('auto_apply', True) and task_name not in include:
                continue
            if skip_sudo and _requires_sudo(task['run']):
                _journal_configure(journal, run_id, item_id=task_name, action='run', outcome='skipped', error='requires sudo')
                if self._progress is not None:
                    self._progress.on_config_task_skipped(task_name, 'requires sudo')
                continue
            for command in task['run']:
                _journal_configure(journal, run_id, event='action_started', item_id=task_name, action='run')
                if self._progress is not None:
                    self._progress.on_config_task(task_name, command)
                exit_code = self._executor.run(command, quiet=False)
                if exit_code != 0:
                    _journal_configure(
                        journal,
                        run_id,
                        item_id=task_name,
                        action='run',
                        outcome='failure',
                        error=f'exit {exit_code}: {command}',
                    )
                    return exit_code
                _journal_configure(journal, run_id, item_id=task_name, action='run', outcome='success')
        return 0

    def verify(self) -> dict[str, object]:
        return self.status()


def _journal_configure(
    journal: object | None,
    run_id: str | None,
    *,
    item_id: str,
    action: str,
    event: str = 'action_finished',
    outcome: str | None = None,
    error: str | None = None,
) -> None:
    if journal is None or run_id is None:
        return
    payload: dict[str, object] = {
        'run_id': run_id,
        'event': event,
        'kind': 'apply',
        'domain': 'configure',
        'item_id': item_id,
        'action': action,
    }
    if outcome is not None:
        payload['outcome'] = outcome
    if error is not None:
        payload['error'] = error
    journal.append(payload)


def _evaluate_task_statuses(
    manifest: dict[str, dict[str, Any]],
    executor: CommandExecutorProtocol,
) -> list[ConfigureTaskStatus]:
    statuses: list[ConfigureTaskStatus] = []
    for task_name in _topological_order(manifest):
        task = manifest[task_name]
        has_checklist = 'checklist' in task
        needs_run = False
        if 'run' in task:
            verify = task.get('verify')
            if verify == 'always':
                needs_run = True
            else:
                needs_run = any(executor.run(command, quiet=True) != 0 for command in verify)
        statuses.append(ConfigureTaskStatus(name=task_name, needs_run=needs_run, has_checklist=has_checklist))
    return statuses


def _topological_order(manifest: dict[str, dict[str, Any]]) -> list[str]:
    visited: set[str] = set()
    ordered: list[str] = []

    def visit(task_name: str) -> None:
        if task_name in visited:
            return
        visited.add(task_name)
        for dep in manifest[task_name].get('deps', []):
            visit(dep)
        ordered.append(task_name)

    for task_name in manifest:
        visit(task_name)
    return ordered
