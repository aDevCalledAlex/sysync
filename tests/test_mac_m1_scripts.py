from __future__ import annotations

from pathlib import Path
import importlib.util
import subprocess
import sys
import textwrap


REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS = REPO_ROOT / 'config/setup/config/mac/scripts'


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


MANAGE_DOCK = _load_module(_SCRIPTS / 'manage_dock.py', 'manage_dock')
MANAGE_DUTI = _load_module(_SCRIPTS / 'manage_duti.py', 'manage_duti')
ENSURE_FISH = _load_module(_SCRIPTS / 'ensure_default_fish_shell.py', 'ensure_default_fish_shell')
ENSURE_FNM = _load_module(_SCRIPTS / 'ensure_fnm_lts.py', 'ensure_fnm_lts')


def test_manage_dock_parses_dockutil_output() -> None:
    apps, others = MANAGE_DOCK.parse_dockutil_list(
        textwrap.dedent(
            '''
            Activity Monitor\tfile:///System/Applications/Utilities/Activity%20Monitor.app/\tpersistentApps\t...\n
            Cursor\tfile:///Applications/Cursor.app/\tpersistentApps\t...\n
            Downloads\tfile:///Users/ajp37/Downloads/\tpersistentOthers\t...\n
            '''
        )
    )

    assert apps == ['Activity Monitor', 'Cursor']
    assert others == ['Downloads']


def test_manage_dock_loads_simple_app_names(tmp_path: Path) -> None:
    spec_path = tmp_path / 'dock.yaml'
    spec_path.write_text(
        textwrap.dedent(
            '''
            apps:
              - Cursor
              - WezTerm
            others:
              - path: ~/Downloads
                view: grid
                display: folder
                section: others
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    apps, others = MANAGE_DOCK.load_spec(spec_path)

    assert [app.app for app in apps] == ['Cursor', 'WezTerm']
    assert others[0].path == '~/Downloads'


def test_manage_dock_capture_writes_current_app_order_and_preserves_known_folders(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    spec_path = tmp_path / 'dock.yaml'
    spec_path.write_text(
        textwrap.dedent(
            '''
            apps:
              - Cursor
              - WezTerm
            others:
              - path: ~/Downloads
                view: grid
                display: folder
                section: others
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    def fake_run(command, check=True, capture_output=True, text=True):
        assert command == ['dockutil', '--list']
        stdout = (
            'WezTerm\tfile:///Applications/WezTerm.app/\tpersistentApps\t...\n'
            'Cursor\tfile:///Applications/Cursor.app/\tpersistentApps\t...\n'
            'Downloads\tfile:///Users/ajp37/Downloads/\tpersistentOthers\t...\n'
            'Projects\tfile:///Users/ajp37/Projects/\tpersistentOthers\t...\n'
        )
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')

    monkeypatch.setattr(MANAGE_DOCK.subprocess, 'run', fake_run)

    exit_code = MANAGE_DOCK.capture(spec_path)

    assert exit_code == 0
    apps, others = MANAGE_DOCK.load_spec(spec_path)
    assert [app.app for app in apps] == ['WezTerm', 'Cursor']
    assert [folder.path for folder in others] == ['~/Downloads']
    assert 'Projects' in capsys.readouterr().out


def test_manage_duti_verify_checks_all_extensions(tmp_path: Path) -> None:
    spec_path = tmp_path / 'duti.yaml'
    spec_path.write_text(
        textwrap.dedent(
            '''
            app: Cursor
            extensions:
              - py
              - md
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    MANAGE_DUTI.resolve_bundle_id = lambda app_name: 'com.example.cursor'
    MANAGE_DUTI.extension_bundle_id = lambda extension: 'com.example.cursor'
    assert MANAGE_DUTI.verify(spec_path) == 0

    MANAGE_DUTI.resolve_bundle_id = lambda app_name: 'com.example.cursor'
    MANAGE_DUTI.extension_bundle_id = lambda extension: 'wrong.bundle'
    assert MANAGE_DUTI.verify(spec_path) == 1


def test_manage_duti_apply_continues_past_a_dynamic_uti_failure_that_is_already_correct(
    tmp_path: Path, monkeypatch
) -> None:
    spec_path = tmp_path / 'duti.yaml'
    spec_path.write_text(
        textwrap.dedent(
            '''
            app: Cursor
            extensions:
              - jsx
              - ts
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    def fake_run(command, check=False, capture_output=True, text=True):
        if command[:2] == ['duti', '-s']:
            extension = command[3]
            returncode = 1 if extension == 'jsx' else 0
            return subprocess.CompletedProcess(command, returncode, stdout='', stderr='error -50')
        raise AssertionError(command)

    monkeypatch.setattr(MANAGE_DUTI.subprocess, 'run', fake_run)
    monkeypatch.setattr(MANAGE_DUTI, 'resolve_bundle_id', lambda app_name: 'com.example.cursor')
    monkeypatch.setattr(MANAGE_DUTI, 'extension_bundle_id', lambda extension: 'com.example.cursor')

    assert MANAGE_DUTI.apply(spec_path) == 0


def test_manage_duti_apply_reports_a_genuine_failure(tmp_path: Path, monkeypatch, capsys) -> None:
    spec_path = tmp_path / 'duti.yaml'
    spec_path.write_text(
        textwrap.dedent(
            '''
            app: Cursor
            extensions:
              - jsx
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    monkeypatch.setattr(
        MANAGE_DUTI.subprocess,
        'run',
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1, stdout='', stderr='error -50'),
    )
    monkeypatch.setattr(MANAGE_DUTI, 'resolve_bundle_id', lambda app_name: 'com.example.cursor')
    monkeypatch.setattr(MANAGE_DUTI, 'extension_bundle_id', lambda extension: 'someone.else')

    assert MANAGE_DUTI.apply(spec_path) == 1
    assert 'jsx' in capsys.readouterr().out


def test_ensure_fish_verify_checks_shell_registration_and_default(monkeypatch) -> None:
    monkeypatch.setattr(ENSURE_FISH, 'fish_path', lambda: '/opt/homebrew/bin/fish')
    monkeypatch.setattr(ENSURE_FISH.Path, 'read_text', lambda self, encoding='utf-8': '/bin/zsh\n/opt/homebrew/bin/fish\n')
    monkeypatch.setattr(ENSURE_FISH.getpass, 'getuser', lambda: 'ajp37')
    monkeypatch.setattr(
        ENSURE_FISH.subprocess,
        'run',
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, stdout='UserShell: /opt/homebrew/bin/fish\n', stderr=''),
    )

    assert ENSURE_FISH.verify() == 0


def test_ensure_fnm_verify_compares_current_to_latest(monkeypatch) -> None:
    def fake_run(command, check=True, capture_output=True, text=True):
        if command[:2] == ['fnm', 'list-remote']:
            return subprocess.CompletedProcess(command, 0, stdout='v24.14.0 (Krypton)\n', stderr='')
        if command[:2] == ['fnm', 'current']:
            return subprocess.CompletedProcess(command, 0, stdout='v24.14.0\n', stderr='')
        raise AssertionError(command)

    monkeypatch.setattr(ENSURE_FNM.subprocess, 'run', fake_run)
    assert ENSURE_FNM.verify() == 0
