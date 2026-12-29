from __future__ import annotations

from pathlib import Path
import sys


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.journal import JournalWriter
from sysync.view_snapshot import (
    ViewSnapshotReader,
    build_packages_view_items,
    build_updates_view_items,
    default_extension_updates_view_path,
    default_extensions_view_path,
    default_packages_view_path,
    default_updates_view_path,
    patch_packages_view_action,
    patch_updates_view_action,
    patch_updates_view_actions,
    write_packages_view,
    write_raw_view,
    write_updates_view,
)


def test_default_updates_view_path(tmp_path: Path) -> None:
    assert default_updates_view_path(tmp_path) == tmp_path / '.local/latest-updates-view.json'


def test_default_packages_view_path(tmp_path: Path) -> None:
    assert default_packages_view_path(tmp_path) == tmp_path / '.local/latest-packages-view.json'


def test_default_extension_view_paths(tmp_path: Path) -> None:
    assert default_extensions_view_path(tmp_path) == tmp_path / '.local/latest-extensions-view.json'
    assert default_extension_updates_view_path(tmp_path) == tmp_path / '.local/latest-extension-updates-view.json'


def test_build_updates_view_items_defaults_match_ui() -> None:
    candidates = [
        {'package_id': 'ripgrep', 'current_version': '13', 'latest_version': '14', 'requires_manual_update': False},
        {'package_id': 'displaylink', 'current_version': '1', 'latest_version': '2', 'requires_manual_update': True},
        {'package_id': 'wezterm', 'current_version': '1', 'latest_version': '2', 'requires_manual_update': False},
        {'package_id': 'fzf', 'current_version': '1', 'latest_version': '1', 'requires_manual_update': False},
    ]
    decisions = [
        {'package_id': 'wezterm', 'action': 'skip'},
        # A decision from an older inventory cannot override the current version facts.
        {'package_id': 'fzf', 'action': 'update'},
    ]

    items = build_updates_view_items(candidates, decisions)

    by_id = {item['package_id']: item for item in items}
    assert by_id['ripgrep']['action'] == 'update'
    assert by_id['ripgrep']['current_version'] == '13'
    assert by_id['ripgrep']['latest_version'] == '14'
    assert by_id['displaylink']['action'] == 'skip'
    assert by_id['wezterm']['action'] == 'skip'
    assert by_id['fzf']['action'] == 'skip'


def test_build_packages_view_items_defaults_to_skip_and_matches_state() -> None:
    candidates = [
        {'package_id': 'hello', 'state': 'undeclared', 'detected_label': 'manual'},
        {'package_id': 'claude', 'state': 'wrong_source', 'detected_label': 'brew/cask'},
    ]
    decisions = [
        {'package_id': 'hello', 'state': 'undeclared', 'action': 'uninstall'},
        {'package_id': 'claude', 'state': 'missing', 'action': 'install'},  # wrong state -- ignore
    ]

    items = build_packages_view_items(candidates, decisions)

    by_id = {item['package_id']: item for item in items}
    assert by_id['hello']['action'] == 'uninstall'
    assert by_id['claude']['action'] == 'skip'


def test_write_updates_view_persists_and_journals(tmp_path: Path) -> None:
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')
    path = tmp_path / 'latest-updates-view.json'

    payload = write_updates_view(
        path=path,
        candidates=[{'package_id': 'ripgrep', 'current_version': '13', 'latest_version': '14'}],
        update_decisions=[],
        source='updates',
        journal=journal,
    )

    assert payload['items'][0]['action'] == 'update'
    assert ViewSnapshotReader(path=path).read()['items'][0]['latest_version'] == '14'
    assert journal.read_all()[0]['event'] == 'snapshot_written'
    assert journal.read_all()[0]['count'] == 1


def test_write_packages_view_persists_known_ids_and_journals(tmp_path: Path) -> None:
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')
    path = default_packages_view_path(tmp_path)

    payload = write_packages_view(
        path=path,
        candidates=[{'package_id': 'hello', 'state': 'undeclared'}],
        package_decisions=[{'package_id': 'hello', 'state': 'undeclared', 'action': 'declare'}],
        known_ids=['hello', 'ripgrep'],
        source='candidates',
        journal=journal,
    )

    assert payload['domain'] == 'packages'
    assert payload['items'][0]['action'] == 'declare'
    assert payload['known_ids'] == ['hello', 'ripgrep']
    assert ViewSnapshotReader(path=path).read()['items'][0]['action'] == 'declare'
    event = journal.read_all()[0]
    assert event['event'] == 'snapshot_written'
    assert event['kind'] == 'packages'
    assert event['source'] == 'candidates'
    assert event['count'] == 1


def test_write_raw_view_persists_extension_inventory(tmp_path: Path) -> None:
    path = default_extensions_view_path(tmp_path)

    payload = write_raw_view(
        path=path,
        domain='extensions',
        candidates=[{'id': 'dbaeumer.vscode-eslint', 'state': 'correct'}],
        source='candidates',
    )

    assert payload['domain'] == 'extensions'
    assert ViewSnapshotReader(path=path).read()['items'][0]['id'] == 'dbaeumer.vscode-eslint'


def test_patch_preserves_snapshot_profile(tmp_path: Path) -> None:
    path = default_packages_view_path(tmp_path)
    write_packages_view(
        path=path,
        candidates=[{'package_id': 'hello', 'state': 'undeclared'}],
        package_decisions=[],
        source='candidates',
        profile='mac',
    )

    patched = patch_packages_view_action(
        path=path,
        package_id='hello',
        action='declare',
        state='undeclared',
    )

    assert patched is not None
    assert patched['profile'] == 'mac'


def test_patch_updates_view_action_changes_selected_action(tmp_path: Path) -> None:
    path = tmp_path / 'latest-updates-view.json'
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')
    write_updates_view(
        path=path,
        candidates=[{'package_id': 'ripgrep', 'current_version': '13', 'latest_version': '14'}],
        update_decisions=[],
        source='updates',
    )

    patched = patch_updates_view_action(
        path=path, package_id='ripgrep', action='skip', source='decide', journal=journal
    )

    assert patched is not None
    assert patched['items'][0]['action'] == 'skip'
    assert patched['items'][0]['current_version'] == '13'
    assert journal.read_all()[-1]['event'] == 'snapshot_patched'
    assert journal.read_all()[-1]['action'] == 'skip'


def test_patch_packages_view_action_sets_owner_for_pick(tmp_path: Path) -> None:
    path = default_packages_view_path(tmp_path)
    write_packages_view(
        path=path,
        candidates=[{'package_id': 'agent', 'state': 'undeclared'}],
        package_decisions=[],
        known_ids=['agent', 'cursor'],
        source='candidates',
    )

    patched = patch_packages_view_action(
        path=path,
        package_id='agent',
        action='pick',
        state='undeclared',
        owner_id='cursor',
        source='decide',
    )

    assert patched is not None
    assert patched['items'][0]['action'] == 'pick'
    assert patched['items'][0]['owner_id'] == 'cursor'
    assert patched['known_ids'] == ['agent', 'cursor']


def test_patch_updates_view_actions_bulk(tmp_path: Path) -> None:
    path = tmp_path / 'latest-updates-view.json'
    write_updates_view(
        path=path,
        candidates=[
            {'package_id': 'ripgrep', 'current_version': '13', 'latest_version': '14'},
            {'package_id': 'fzf', 'current_version': '0.1', 'latest_version': '0.2'},
        ],
        update_decisions=[],
        source='updates',
    )

    patched = patch_updates_view_actions(
        path=path, actions={'ripgrep': 'skip', 'fzf': 'update'}, source='updates-seed'
    )

    assert patched is not None
    by_id = {item['package_id']: item['action'] for item in patched['items']}
    assert by_id == {'ripgrep': 'skip', 'fzf': 'update'}
