from __future__ import annotations

from pathlib import Path
import sys

import pytest


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.decisions import DecisionStore
from sysync.journal import JournalWriter
from sysync.review import run_apply, run_apply_updates, run_decide, run_review


class FakeReconciler:
    def __init__(self, *, candidates: list[object] | None = None, sync_declared_exit: int = 0) -> None:
        self._candidates = candidates or []
        self.sync_declared_exit = sync_declared_exit
        self.applied: list[dict[str, object]] | None = None
        self.calls: list[str] = []

    def pending_candidates(self) -> list[object]:
        self.calls.append('pending_candidates')
        return self._candidates

    def apply_decisions(self, decisions: list[dict[str, object]], **kwargs) -> int:
        self.calls.append('apply_decisions')
        self.applied = decisions
        return 0

    def sync_declared(self, **kwargs) -> int:
        self.calls.append('sync_declared')
        return self.sync_declared_exit


class FakeUpdateReconciler:
    def __init__(self, *, exit_code: int = 0) -> None:
        self.exit_code = exit_code
        self.calls: list[list[dict[str, object]]] = []
        self.log_writers: list[object] = []
        self.on_phases: list[object] = []

    def apply_updates(self, decisions: list[dict[str, object]], *, log_writer=None, on_phase=None, include_manual_ids=frozenset(), run_id=None, journal=None) -> int:
        self.calls.append(decisions)
        self.log_writers.append(log_writer)
        self.on_phases.append(on_phase)
        return self.exit_code


class FakeConfigureReconciler:
    def __init__(self, *, exit_code: int = 0) -> None:
        self.exit_code = exit_code
        self.calls = 0
        self.include_calls: list[frozenset[str]] = []
        self.skip_sudo_calls: list[bool] = []

    def sync(self, *, include: frozenset[str] = frozenset(), skip_sudo: bool = False, **kwargs) -> int:
        self.calls += 1
        self.include_calls.append(include)
        self.skip_sudo_calls.append(skip_sudo)
        return self.exit_code


class FakeResolver:
    def __init__(self, decisions: list[dict[str, object]]) -> None:
        self._decisions = decisions
        self.calls: list[object] = []

    def resolve(self, candidates: object) -> list[dict[str, object]]:
        self.calls.append(candidates)
        return self._decisions


def _lifecycle_recorder() -> tuple[list[str], dict[str, object]]:
    events: list[str] = []
    fns = {
        'ensure_ui_server': lambda: events.append('ensure'),
        'open_review_tab': lambda: events.append('open'),
        'shutdown_ui_server': lambda: events.append('shutdown'),
    }
    return events, fns


def test_run_review_resolves_extensions_before_packages_and_persists_both(tmp_path: Path) -> None:
    events, fns = _lifecycle_recorder()
    package_reconciler = FakeReconciler(candidates=['pkg-a'])
    extension_reconciler = FakeReconciler(candidates=['ext-a'])
    package_resolver = FakeResolver([{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}])
    extension_resolver = FakeResolver([{'extension_id': 'ext-a', 'action': 'remove'}])
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    run_review(
        package_reconciler=package_reconciler,
        extension_reconciler=extension_reconciler,
        package_resolver=package_resolver,
        extension_resolver=extension_resolver,
        store=store,
        **fns,
    )

    assert events == ['ensure', 'open', 'shutdown']
    assert extension_resolver.calls == [['ext-a']]
    assert package_resolver.calls == [['pkg-a']]
    assert store.load() == {
        'packages': [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}],
        'extensions': [{'extension_id': 'ext-a', 'action': 'remove'}],
        'updates': [],
        'extension_updates': [],
    }


def test_run_review_only_extensions_skips_packages(tmp_path: Path) -> None:
    _events, fns = _lifecycle_recorder()
    package_reconciler = FakeReconciler(candidates=['pkg-a'])
    extension_reconciler = FakeReconciler(candidates=['ext-a'])
    package_resolver = FakeResolver([])
    extension_resolver = FakeResolver([{'extension_id': 'ext-a', 'action': 'remove'}])
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    run_review(
        package_reconciler=package_reconciler,
        extension_reconciler=extension_reconciler,
        package_resolver=package_resolver,
        extension_resolver=extension_resolver,
        store=store,
        only='extensions',
        **fns,
    )

    assert package_resolver.calls == []
    assert store.load()['packages'] == []


def test_run_apply_applies_extensions_then_packages_then_configure_and_clears_store(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save(
        {
            'packages': [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}],
            'extensions': [{'extension_id': 'ext-a', 'action': 'remove'}],
        }
    )
    package_reconciler = FakeReconciler()
    extension_reconciler = FakeReconciler()
    configure_reconciler = FakeConfigureReconciler()

    exit_code = run_apply(
        package_reconciler=package_reconciler,
        extension_reconciler=extension_reconciler,
        configure_reconciler=configure_reconciler,
        store=store,
        review_if_empty=lambda: pytest.fail('review_if_empty should not run when store has decisions'),
    )

    assert exit_code == 0
    assert extension_reconciler.calls == ['sync_declared', 'apply_decisions']
    assert extension_reconciler.applied == [{'extension_id': 'ext-a', 'action': 'remove'}]
    assert package_reconciler.applied == [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}]
    assert configure_reconciler.calls == 1
    assert configure_reconciler.include_calls == [frozenset()]
    assert store.load() == {'packages': [], 'extensions': [], 'updates': [], 'extension_updates': []}


def test_run_apply_forwards_include_configure_tasks(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'skip'}], 'extensions': []})
    configure_reconciler = FakeConfigureReconciler()

    run_apply(
        package_reconciler=FakeReconciler(),
        extension_reconciler=FakeReconciler(),
        configure_reconciler=configure_reconciler,
        store=store,
        review_if_empty=lambda: pytest.fail('should not review'),
        include_configure_tasks=frozenset({'dockutil'}),
    )

    assert configure_reconciler.include_calls == [frozenset({'dockutil'})]


def test_run_apply_forwards_skip_sudo(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'skip'}], 'extensions': []})
    configure_reconciler = FakeConfigureReconciler()

    run_apply(
        package_reconciler=FakeReconciler(),
        extension_reconciler=FakeReconciler(),
        configure_reconciler=configure_reconciler,
        store=store,
        review_if_empty=lambda: pytest.fail('should not review'),
        skip_sudo=True,
    )

    assert configure_reconciler.skip_sudo_calls == [True]


def test_run_apply_journals_failure_exit_code_when_package_apply_raises(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [{'package_id': 'windows-app', 'state': 'undeclared', 'action': 'uninstall'}], 'extensions': []})
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')

    class RaisingPackageReconciler(FakeReconciler):
        def apply_decisions(self, decisions: list[dict[str, object]], **kwargs) -> int:
            raise FileNotFoundError(2, 'No such file or directory', '/Applications/Windows App.app')

    with pytest.raises(FileNotFoundError):
        run_apply(
            package_reconciler=RaisingPackageReconciler(),
            extension_reconciler=FakeReconciler(),
            configure_reconciler=FakeConfigureReconciler(),
            store=store,
            review_if_empty=lambda: pytest.fail('should not review'),
            only='packages',
            journal=journal,
        )

    finished = [event for event in journal.read_all() if event['event'] == 'run_finished']
    assert len(finished) == 1
    assert finished[0]['exit_code'] == 1
    assert finished[0]['kind'] == 'apply'
    errors = [event for event in journal.read_all() if event['event'] == 'error']
    assert len(errors) == 1
    assert 'FileNotFoundError' in str(errors[0]['message'])
    assert errors[0]['kind'] == 'apply'


def test_run_apply_reviews_first_when_store_is_empty(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    reviewed = []

    def review_if_empty() -> None:
        reviewed.append(True)
        store.save({'packages': [], 'extensions': []})

    exit_code = run_apply(
        package_reconciler=FakeReconciler(),
        extension_reconciler=FakeReconciler(),
        configure_reconciler=FakeConfigureReconciler(),
        store=store,
        review_if_empty=review_if_empty,
    )

    assert reviewed == [True]
    assert exit_code == 0


def test_run_apply_stops_and_does_not_clear_store_on_extension_sync_failure(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}], 'extensions': []})
    package_reconciler = FakeReconciler()
    extension_reconciler = FakeReconciler(sync_declared_exit=1)

    exit_code = run_apply(
        package_reconciler=package_reconciler,
        extension_reconciler=extension_reconciler,
        configure_reconciler=FakeConfigureReconciler(),
        store=store,
        review_if_empty=lambda: pytest.fail('should not review'),
    )

    assert exit_code == 1
    assert package_reconciler.applied is None
    assert store.load() != {}


def test_run_apply_only_packages_never_touches_pending_extension_decisions(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save(
        {
            'packages': [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}],
            'extensions': [{'extension_id': 'ext-a', 'action': 'remove'}],
        }
    )
    package_reconciler = FakeReconciler()
    extension_reconciler = FakeReconciler()

    exit_code = run_apply(
        package_reconciler=package_reconciler,
        extension_reconciler=extension_reconciler,
        configure_reconciler=FakeConfigureReconciler(),
        store=store,
        review_if_empty=lambda: pytest.fail('should not review'),
        only='packages',
    )

    assert exit_code == 0
    assert extension_reconciler.calls == []
    assert store.load() == {
        'packages': [],
        'extensions': [{'extension_id': 'ext-a', 'action': 'remove'}],
        'updates': [],
        'extension_updates': [],
    }


def test_run_apply_only_packages_skips_extensions_and_configure(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}], 'extensions': []})
    package_reconciler = FakeReconciler()
    extension_reconciler = FakeReconciler()
    configure_reconciler = FakeConfigureReconciler()

    exit_code = run_apply(
        package_reconciler=package_reconciler,
        extension_reconciler=extension_reconciler,
        configure_reconciler=configure_reconciler,
        store=store,
        review_if_empty=lambda: pytest.fail('should not review'),
        only='packages',
    )

    assert exit_code == 0
    assert extension_reconciler.calls == []
    assert configure_reconciler.calls == 0
    assert package_reconciler.applied == [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}]


class _Candidate:
    def __init__(self, package_id: str, state: str) -> None:
        self.package_id = package_id
        self.state = state


def test_run_decide_rejects_an_ambiguous_id_without_state() -> None:
    candidates = [_Candidate('audible', 'missing'), _Candidate('audible', 'undeclared')]

    with pytest.raises(ValueError, match='Multiple pending'):
        run_decide(
            domain='packages',
            item_id='audible',
            action='skip',
            owner_id=None,
            manifest_source=None,
            candidates=candidates,
            id_getter=lambda c: c.package_id,
            state_getter=lambda c: c.state,
            allowed_actions=lambda c: ('pick', 'skip'),
            store=DecisionStore(path=Path('/dev/null')),
        )


def test_run_decide_disambiguates_same_id_with_state(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    candidates = [_Candidate('audible', 'missing'), _Candidate('audible', 'undeclared')]

    run_decide(
        domain='packages',
        item_id='audible',
        action='undeclare',
        owner_id=None,
        manifest_source=None,
        candidates=candidates,
        id_getter=lambda c: c.package_id,
        state_getter=lambda c: c.state,
        allowed_actions=lambda c: ('pick', 'skip', 'undeclare') if c.state == 'missing' else ('pick', 'skip', 'declare'),
        store=store,
        state='missing',
    )

    assert store.load()['packages'] == [{'package_id': 'audible', 'action': 'undeclare', 'state': 'missing'}]


def test_run_decide_records_an_allowed_action(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    candidate = _Candidate('agent', 'undeclared')

    run_decide(
        domain='packages',
        item_id='agent',
        action='declare',
        owner_id=None,
        candidates=[candidate],
        id_getter=lambda c: c.package_id,
        state_getter=lambda c: c.state,
        allowed_actions=lambda c: ('pick', 'skip', 'declare'),
        manifest_source=None,
        store=store,
    )

    assert store.load()['packages'] == [{'package_id': 'agent', 'action': 'declare', 'state': 'undeclared'}]


def test_run_decide_records_a_manifest_source_override_for_declare(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    candidate = _Candidate('anki', 'undeclared')

    run_decide(
        domain='packages',
        item_id='anki',
        action='declare',
        owner_id=None,
        manifest_source='cask',
        candidates=[candidate],
        id_getter=lambda c: c.package_id,
        state_getter=lambda c: c.state,
        allowed_actions=lambda c: ('pick', 'skip', 'declare'),
        store=store,
    )

    assert store.load()['packages'] == [
        {'package_id': 'anki', 'action': 'declare', 'state': 'undeclared', 'manifest_source': 'cask'}
    ]


def test_run_decide_rejects_a_manifest_source_override_for_a_non_declare_action() -> None:
    candidate = _Candidate('agent', 'undeclared')

    with pytest.raises(ValueError, match='only meaningful'):
        run_decide(
            domain='packages',
            item_id='agent',
            action='skip',
            owner_id=None,
            manifest_source='cask',
            candidates=[candidate],
            id_getter=lambda c: c.package_id,
            state_getter=lambda c: c.state,
            allowed_actions=lambda c: ('pick', 'skip'),
            store=DecisionStore(path=Path('/dev/null')),
        )


def test_run_decide_rejects_an_action_not_allowed_for_current_state() -> None:
    candidate = _Candidate('agent', 'missing')

    with pytest.raises(ValueError, match='not allowed'):
        run_decide(
            domain='packages',
            item_id='agent',
            action='declare',
            owner_id=None,
            manifest_source=None,
            candidates=[candidate],
            id_getter=lambda c: c.package_id,
            state_getter=lambda c: c.state,
            allowed_actions=lambda c: ('pick', 'skip', 'undeclare'),
            store=DecisionStore(path=Path('/dev/null')),
        )


def test_run_decide_rejects_an_unknown_id() -> None:
    candidate = _Candidate('agent', 'undeclared')

    with pytest.raises(ValueError, match='No pending'):
        run_decide(
            domain='packages',
            item_id='does-not-exist',
            action='skip',
            owner_id=None,
            manifest_source=None,
            candidates=[candidate],
            id_getter=lambda c: c.package_id,
            state_getter=lambda c: c.state,
            allowed_actions=lambda c: ('pick', 'skip'),
            store=DecisionStore(path=Path('/dev/null')),
        )


def test_run_decide_records_owner_id_for_pick_action(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    candidate = _Candidate('agent', 'undeclared')

    run_decide(
        domain='packages',
        item_id='agent',
        action='pick',
        owner_id='cursor',
        manifest_source=None,
        candidates=[candidate],
        id_getter=lambda c: c.package_id,
        state_getter=lambda c: c.state,
        allowed_actions=lambda c: ('pick', 'skip', 'declare'),
        store=store,
    )

    assert store.load()['packages'] == [{'package_id': 'agent', 'action': 'pick', 'state': 'undeclared', 'owner_id': 'cursor'}]


def test_run_apply_updates_defaults_to_updating_everything_when_store_is_empty(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    reconciler = FakeUpdateReconciler()

    exit_code = run_apply_updates(package_reconciler=reconciler, store=store)

    assert exit_code == 0
    assert reconciler.calls == [[]]
    assert store.load()['updates'] == []


def test_run_apply_updates_extensions_domain_uses_extension_store(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save(
        {
            'packages': [],
            'extensions': [],
            'updates': [{'package_id': 'ripgrep', 'action': 'skip'}],
            'extension_updates': [{'package_id': 'esbenp.prettier-vscode', 'action': 'skip'}],
        }
    )
    packages = FakeUpdateReconciler()
    extensions = FakeUpdateReconciler()

    exit_code = run_apply_updates(
        extension_reconciler=extensions, store=store, domain='extensions'
    )

    assert exit_code == 0
    assert packages.calls == []
    assert extensions.calls == [[{'package_id': 'esbenp.prettier-vscode', 'action': 'skip'}]]
    assert store.load()['extension_updates'] == []
    assert store.load()['updates'] == [{'package_id': 'ripgrep', 'action': 'skip'}]


def test_run_apply_updates_passes_staged_skip_decisions_and_clears_on_success(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [], 'extensions': [], 'updates': [{'package_id': 'wezterm', 'action': 'skip'}]})
    reconciler = FakeUpdateReconciler()

    exit_code = run_apply_updates(package_reconciler=reconciler, store=store)

    assert exit_code == 0
    assert reconciler.calls == [[{'package_id': 'wezterm', 'action': 'skip'}]]
    assert store.load()['updates'] == []


def test_run_apply_updates_does_not_clear_store_on_failure(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [], 'extensions': [], 'updates': [{'package_id': 'wezterm', 'action': 'skip'}]})
    reconciler = FakeUpdateReconciler(exit_code=1)

    exit_code = run_apply_updates(package_reconciler=reconciler, store=store)

    assert exit_code == 1
    assert store.load()['updates'] == [{'package_id': 'wezterm', 'action': 'skip'}]


def test_run_apply_updates_announces_phase_and_forwards_log_writer(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    reconciler = FakeUpdateReconciler()
    phases: list[str] = []
    log_writer = object()

    run_apply_updates(package_reconciler=reconciler, store=store, on_phase=phases.append, log_writer=log_writer)

    assert phases == ['checking for updates']
    assert reconciler.log_writers == [log_writer]


def test_run_apply_journals_run_started_and_finished(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'skip'}], 'extensions': []})
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')

    exit_code = run_apply(
        package_reconciler=FakeReconciler(),
        extension_reconciler=FakeReconciler(),
        configure_reconciler=FakeConfigureReconciler(),
        store=store,
        review_if_empty=lambda: pytest.fail('should not review'),
        journal=journal,
    )

    assert exit_code == 0
    events = journal.read_all()
    assert events[0]['event'] == 'run_started'
    assert events[0]['kind'] == 'apply'
    assert events[-1]['event'] == 'run_finished'
    assert events[-1]['exit_code'] == 0
    assert events[0]['run_id'] == events[-1]['run_id']
    assert any(event.get('name') == 'applying package decisions' for event in events)


def test_run_apply_updates_journals_run_and_wraps_log_writer(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    reconciler = FakeUpdateReconciler()
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')
    log_writer = object()

    exit_code = run_apply_updates(
        package_reconciler=reconciler, store=store, log_writer=log_writer, journal=journal
    )

    assert exit_code == 0
    events = journal.read_all()
    assert events[0]['event'] == 'run_started'
    assert events[0]['kind'] == 'apply-updates'
    assert events[-1]['event'] == 'run_finished'
    assert reconciler.log_writers[0] is not log_writer
    assert reconciler.log_writers[0].inner is log_writer
