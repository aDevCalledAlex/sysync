from __future__ import annotations

from pathlib import Path
import sys


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.decisions import DecisionStore, default_decisions_path
from sysync.decisions import ApprovedDecisionStore


def test_approval_executes_frozen_decisions_and_preserves_later_edits(tmp_path: Path) -> None:
    import json
    store = DecisionStore(tmp_path / 'decisions.yaml')
    original = {'package_id': 'tool', 'state': 'undeclared', 'action': 'declare'}
    store.add_decision('packages', original)
    approval = tmp_path / 'approved.json'
    approval.write_text(json.dumps({'packages': [original]}))
    frozen = ApprovedDecisionStore(store.path, approval)
    replacement = {**original, 'action': 'skip'}
    store.add_decision('packages', replacement)
    store.add_decision('packages', {'package_id': 'later', 'state': 'missing', 'action': 'install'})
    assert frozen.load()['packages'] == [original]
    frozen.clear('packages')
    assert store.load()['packages'] == [replacement, {'package_id': 'later', 'state': 'missing', 'action': 'install'}]


def test_concurrent_decision_edits_do_not_lose_rows(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    store = DecisionStore(tmp_path / 'decisions.yaml')
    def add(index: int) -> None:
        store.add_decision('packages', {'package_id': f'tool-{index}', 'action': 'skip'})
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(add, range(24)))
    assert len(store.load()['packages']) == 24


def test_default_decisions_path_lives_under_local_state(tmp_path: Path) -> None:
    assert default_decisions_path(tmp_path) == tmp_path / '.local/sysync-decisions.yaml'


def test_load_returns_empty_domains_when_no_file_exists(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    assert store.load() == {'packages': [], 'extensions': [], 'updates': [], 'extension_updates': []}
    assert store.is_empty() is True


def test_save_then_load_round_trips_both_domains(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    store.save(
        {
            'packages': [{'package_id': 'agent', 'state': 'undeclared', 'action': 'declare'}],
            'extensions': [{'extension_id': 'foo.bar', 'action': 'remove'}],
        }
    )

    assert store.load() == {
        'packages': [{'package_id': 'agent', 'state': 'undeclared', 'action': 'declare'}],
        'extensions': [{'extension_id': 'foo.bar', 'action': 'remove'}],
        'updates': [],
        'extension_updates': [],
    }
    assert store.is_empty() is False


def test_clear_removes_the_file(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [{'package_id': 'agent', 'state': 'undeclared', 'action': 'declare'}]})

    store.clear()

    assert not store.path.exists()
    assert store.load() == {'packages': [], 'extensions': [], 'updates': [], 'extension_updates': []}


def test_clear_one_domain_leaves_the_other_intact(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save(
        {
            'packages': [{'package_id': 'agent', 'state': 'undeclared', 'action': 'declare'}],
            'extensions': [{'extension_id': 'foo.bar', 'action': 'remove'}],
        }
    )

    store.clear(domain='packages')

    assert store.load() == {
        'packages': [],
        'extensions': [{'extension_id': 'foo.bar', 'action': 'remove'}],
        'updates': [],
        'extension_updates': [],
    }


def test_clear_one_domain_deletes_file_once_both_domains_are_empty(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [{'package_id': 'agent', 'state': 'undeclared', 'action': 'declare'}], 'extensions': []})

    store.clear(domain='packages')

    assert not store.path.exists()


def test_is_empty_can_check_a_single_domain(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [{'package_id': 'agent', 'state': 'undeclared', 'action': 'declare'}], 'extensions': []})

    assert store.is_empty(domain='packages') is False
    assert store.is_empty(domain='extensions') is True


def test_add_decision_upserts_by_id(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    store.add_decision('packages', {'package_id': 'agent', 'state': 'undeclared', 'action': 'skip'})
    store.add_decision('packages', {'package_id': 'agent', 'state': 'undeclared', 'action': 'declare'})
    store.add_decision('packages', {'package_id': 'stow', 'state': 'missing', 'action': 'undeclare'})

    assert store.load()['packages'] == [
        {'package_id': 'agent', 'state': 'undeclared', 'action': 'declare'},
        {'package_id': 'stow', 'state': 'missing', 'action': 'undeclare'},
    ]


def test_add_decision_keeps_both_rows_for_the_same_id_in_different_states(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    store.add_decision('packages', {'package_id': 'audible', 'state': 'missing', 'action': 'undeclare'})
    store.add_decision('packages', {'package_id': 'audible', 'state': 'undeclared', 'action': 'declare'})

    assert store.load()['packages'] == [
        {'package_id': 'audible', 'state': 'missing', 'action': 'undeclare'},
        {'package_id': 'audible', 'state': 'undeclared', 'action': 'declare'},
    ]


def test_add_decision_for_extensions_uses_extension_id(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    store.add_decision('extensions', {'extension_id': 'foo.bar', 'action': 'skip'})
    store.add_decision('extensions', {'extension_id': 'foo.bar', 'action': 'remove'})

    assert store.load()['extensions'] == [{'extension_id': 'foo.bar', 'action': 'remove'}]


def test_updates_domain_round_trips_and_upserts_by_package_id(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    store.add_decision('updates', {'package_id': 'ripgrep', 'action': 'update'})
    store.add_decision('updates', {'package_id': 'wezterm', 'action': 'skip'})
    store.add_decision('updates', {'package_id': 'ripgrep', 'action': 'skip'})

    assert store.load() == {
        'packages': [],
        'extensions': [],
        'updates': [
            {'package_id': 'wezterm', 'action': 'skip'},
            {'package_id': 'ripgrep', 'action': 'skip'},
        ],
        'extension_updates': [],
    }
    assert store.is_empty(domain='updates') is False
    assert store.is_empty(domain='packages') is True

    store.clear(domain='updates')

    assert not store.path.exists()
