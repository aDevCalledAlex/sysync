from __future__ import annotations

from pathlib import Path
import subprocess

from sysync.package_state import _discover_current_records, resolve_argv


def test_resolve_argv_uses_pathext_wrapper_from_which(monkeypatch) -> None:
    monkeypatch.setattr(
        'sysync.package_state.shutil.which',
        lambda name, path=None: r'C:\nodejs\npm.CMD' if name == 'npm' else None,
    )

    assert resolve_argv(['npm', 'list', '-g']) == [r'C:\nodejs\npm.CMD', 'list', '-g']


def test_resolve_argv_leaves_explicit_paths_alone(monkeypatch) -> None:
    monkeypatch.setattr('sysync.package_state.shutil.which', lambda name, path=None: 'SHOULD_NOT_RUN')

    argv = [str(Path('C:/tools/npm.cmd')), 'list']
    assert resolve_argv(argv) == argv


def test_discover_keeps_other_sources_when_one_raises(monkeypatch) -> None:
    class Boom:
        manifest_source = 'npm'

        def discover(self, runner, *, platform):
            raise FileNotFoundError(2, 'The system cannot find the file specified')

    class Ok:
        manifest_source = 'winget'

        def discover(self, runner, *, platform):
            return [{'id': 'git', 'source': 'winget'}]

    monkeypatch.setattr('sysync.package_state.discovery_sources', lambda *, platform: (Boom(), Ok()))

    records = _discover_current_records(object(), platform='windows')  # type: ignore[arg-type]

    assert records == [{'id': 'git', 'source': 'winget'}]


def test_windows_collectors_share_one_winget_inventory() -> None:
    class Runner:
        def __init__(self):
            self.winget_calls = 0

        def run(self, command):
            if command[0] != 'winget':
                raise FileNotFoundError(command[0])
            self.winget_calls += 1
            return subprocess.CompletedProcess(command, 0, stdout=(
                'Name        Id               Version  Source\n'
                '--------------------------------------------\n'
                'Git         Git.Git          2.0      winget\n'
                'Local app   Local.App        1.0\n'
            ))

    runner = Runner()
    records = _discover_current_records(runner, platform='windows')

    assert runner.winget_calls == 1
    assert {'id': 'git-git', 'source': 'winget', 'winget_id': 'Git.Git'} in records
    assert {'id': 'local-app', 'source': 'unmanaged', 'name': 'Local app', 'native_id': 'Local.App'} in records
