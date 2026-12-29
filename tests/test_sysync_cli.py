from __future__ import annotations

from pathlib import Path
from io import StringIO
import json
import sys

import pytest
from rich.console import Console
from typer.testing import CliRunner


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.cli import (
    DecideDomain,
    Domain,
    _CliReporter,
    _NdjsonReporter,
    _refresh_drift_view_snapshots,
    _refresh_update_view_snapshot,
    _print_cached_status,
    _select_cached_domains,
    app,
    apply_impl,
    apply_updates_impl,
    decide_impl,
    ensure_repo_root_on_sys_path,
    repo_root,
    review_impl,
    status_impl,
    update_impl,
    updates_seed_impl,
)
from sysync.decisions import DecisionStore, default_decisions_path
from sysync.journal import JournalWriter, default_journal_path
from sysync.status_cache import StatusCacheReader, StatusCacheWriter, default_status_cache_path
from sysync.update_log import UpdateLogWriter, default_update_log_path


class FakeInstaller:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def install_all(self, *, manifest_path: Path, root: Path) -> list[dict[str, object]]:
        self.calls.append({'manifest_path': manifest_path, 'root': root})
        return [{'name': 'sysync', 'status': 'unchanged', 'path': Path('/tmp/sysync')}]


class _FakePackageReconciler:
    def __init__(
        self,
        *,
        candidates: list[object] | None = None,
        known_ids: list[str] | None = None,
        update_candidates: list[object] | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.applied: list[dict[str, object]] | None = None
        self.applied_updates: list[dict[str, object]] | None = None
        self.log_writer = None
        self.include_manual_ids: frozenset[str] = frozenset()
        self._candidates = candidates or []
        self._known_ids = known_ids or []
        self._update_candidates = update_candidates or []

    def status(self) -> dict[str, object]:
        self.calls.append('status')
        return {'has_drift': False}

    def pending_candidates(self, *, on_source_checked=None) -> list[object]:
        self.calls.append('pending_candidates')
        if on_source_checked is not None:
            on_source_checked('fake-source')
        return self._candidates

    def pending_candidates_with_known_ids(self, *, on_source_checked=None) -> tuple[list[object], list[str]]:
        self.calls.append('pending_candidates_with_known_ids')
        if on_source_checked is not None:
            on_source_checked('fake-source')
        return self._candidates, self._known_ids

    def inventory_candidates_with_known_ids(self, *, on_source_checked=None) -> tuple[list[object], list[str]]:
        self.calls.append('inventory_candidates_with_known_ids')
        if on_source_checked is not None:
            on_source_checked('fake-source')
        return self._candidates, self._known_ids

    def apply_decisions(self, decisions: list[dict[str, object]], **kwargs) -> int:
        self.calls.append('apply_decisions')
        self.applied = decisions
        return 0

    def update_status(self) -> dict[str, object]:
        return {'has_drift': False, 'actions': []}

    def update(self) -> int:
        return 0

    def pending_updates(self, *, on_source_checked=None) -> list[object]:
        self.calls.append('pending_updates')
        if on_source_checked is not None:
            on_source_checked('fake-source')
        return self._update_candidates

    def inventory_updates(self, *, on_source_checked=None) -> list[object]:
        self.calls.append('inventory_updates')
        if on_source_checked is not None:
            on_source_checked('fake-source')
        return self._update_candidates

    def apply_updates(self, decisions: list[dict[str, object]], *, log_writer=None, on_phase=None, include_manual_ids=frozenset(), run_id=None, journal=None) -> int:
        self.calls.append('apply_updates')
        self.applied_updates = decisions
        self.log_writer = log_writer
        self.include_manual_ids = include_manual_ids
        return 0


class _FakeConfigReconciler:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def status(self) -> dict[str, object]:
        return {'has_drift': False}

    def sync(self, *, include: frozenset[str] = frozenset(), skip_sudo: bool = False, **kwargs) -> int:
        self.calls.append('sync')
        return 0


class _FakeExtensionReconciler:
    def __init__(self, *, candidates: list[object] | None = None, update_candidates: list[object] | None = None) -> None:
        self.calls: list[str] = []
        self.applied: list[dict[str, object]] | None = None
        self.applied_updates: list[dict[str, object]] | None = None
        self._candidates = candidates or []
        self._update_candidates = update_candidates or []

    def status(self) -> dict[str, object]:
        return {'has_drift': False}

    def pending_candidates(self) -> list[object]:
        self.calls.append('pending_candidates')
        return self._candidates

    def inventory_items(self) -> list[object]:
        self.calls.append('inventory_items')
        return self._candidates

    def pending_updates(self) -> list[object]:
        self.calls.append('pending_updates')
        return self._update_candidates

    def inventory_updates(self) -> list[object]:
        self.calls.append('inventory_updates')
        return self._update_candidates

    def apply_updates(self, decisions: list[dict[str, object]], **kwargs) -> int:
        self.calls.append('apply_updates')
        self.applied_updates = decisions
        return 0

    def apply_decisions(self, decisions: list[dict[str, object]], **kwargs) -> int:
        self.calls.append('apply_decisions')
        self.applied = decisions
        return 0

    def sync_declared(self, **kwargs) -> int:
        self.calls.append('sync_declared')
        return 0


class _FakeReporter:
    def start(self, *, dry_run: bool, mode: str) -> None:
        if mode == 'update':
            print('sysync: update dry run' if dry_run else 'sysync: update mode')
            return
        print('sysync: dry run' if dry_run else 'sysync: apply mode')

    def path_warning(self) -> None:
        print('warning: could not fully ensure sysync is installed on PATH')

    def on_package_action(self, action: dict[str, object]) -> None:
        return None

    def on_config_task(self, task_name: str, command: str) -> None:
        return None

    def on_phase(self, name: str) -> None:
        return None

    def initial_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None:
        return None

    def final_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None:
        return None


class FakeEngine:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.package_reconciler = _FakePackageReconciler()
        self.config_reconciler = _FakeConfigReconciler()
        self.extension_reconciler = _FakeExtensionReconciler()

    def make_package_reconciler(self, reporter):
        self.calls.append('package')
        return self.package_reconciler

    def make_config_reconciler(self, reporter):
        self.calls.append('config')
        return self.config_reconciler

    def make_extension_reconciler(self, reporter):
        self.calls.append('extensions')
        return self.extension_reconciler

    def make_reporter(self):
        self.calls.append('reporter')
        return _FakeReporter()


def test_status_impl_builds_all_domains_and_reports_dry_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    installer = FakeInstaller()
    engine = FakeEngine()

    exit_code = status_impl(root=tmp_path, only=None, installer=installer, engine=engine)

    assert exit_code == 0
    assert engine.calls == ['reporter', 'package', 'config', 'extensions']
    assert installer.calls == [{'manifest_path': tmp_path / 'config/bin/commands.yaml', 'root': tmp_path}]
    assert 'dry run' in capsys.readouterr().out


def test_status_impl_only_extensions_skips_package_and_config(tmp_path: Path) -> None:
    installer = FakeInstaller()
    engine = FakeEngine()

    status_impl(root=tmp_path, only=Domain.extensions, installer=installer, engine=engine)

    assert engine.calls == ['reporter', 'extensions']


def test_status_impl_warns_but_continues_on_path_install_collision(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class CollisionInstaller(FakeInstaller):
        def install_all(self, *, manifest_path: Path, root: Path) -> list[dict[str, object]]:
            super().install_all(manifest_path=manifest_path, root=root)
            return [{'name': 'sysync', 'status': 'collision', 'path': Path('/tmp/sysync')}]

    exit_code = status_impl(root=tmp_path, only=None, installer=CollisionInstaller(), engine=FakeEngine())

    assert exit_code == 0
    assert 'warning' in capsys.readouterr().out.lower()


def test_status_impl_writes_to_status_cache_when_writer_given(tmp_path: Path) -> None:
    cache_path = tmp_path / 'status-cache.json'
    writer = StatusCacheWriter(path=cache_path)

    status_impl(root=tmp_path, only=None, installer=FakeInstaller(), engine=FakeEngine(), status_cache_writer=writer)

    cached = StatusCacheReader(path=cache_path).read()
    assert cached is not None
    assert cached['domain_statuses'] == {
        'packages': {'has_drift': False},
        'configure': {'has_drift': False},
        'extensions': {'has_drift': False},
    }
    assert 'generated_at' in cached


def test_status_impl_without_writer_does_not_create_cache(tmp_path: Path) -> None:
    cache_path = tmp_path / 'status-cache.json'

    status_impl(root=tmp_path, only=None, installer=FakeInstaller(), engine=FakeEngine())

    assert not cache_path.exists()


def test_select_cached_domains_filters_like_build_reconcilers() -> None:
    domain_statuses = {'packages': 1, 'configure': 2, 'extensions': 3}

    assert _select_cached_domains(domain_statuses, None) == domain_statuses
    assert _select_cached_domains(domain_statuses, Domain.packages) == {'packages': 1, 'configure': 2}
    assert _select_cached_domains(domain_statuses, Domain.extensions) == {'extensions': 3}


def test_print_cached_status_errors_when_no_cache(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = _print_cached_status(tmp_path, only=None, json_output=True)

    assert exit_code == 1
    assert 'No cached status yet' in capsys.readouterr().out


def test_print_cached_status_prints_persisted_payload(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    StatusCacheWriter(path=default_status_cache_path(tmp_path)).write(
        {
            'generated_at': '2026-07-14T00:00:00+00:00',
            'domain_statuses': {'packages': {'has_drift': True}, 'configure': {'has_drift': False}},
        }
    )

    exit_code = _print_cached_status(tmp_path, only=None, json_output=True)

    assert exit_code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload['cached'] is True
    assert payload['cached_at'] == '2026-07-14T00:00:00+00:00'
    assert payload['initial'] == {'packages': {'has_drift': True}, 'configure': {'has_drift': False}}


def test_status_command_cached_reads_without_rescanning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('sysync.cli.sysync_config_root', lambda: tmp_path)
    StatusCacheWriter(path=default_status_cache_path(tmp_path)).write(
        {'generated_at': 'sometime', 'domain_statuses': {'packages': {'has_drift': False}}}
    )

    def fail_if_called(*args, **kwargs):
        raise AssertionError('a real scan should not run for --cached')

    monkeypatch.setattr('sysync.cli.status_impl', fail_if_called)

    runner = CliRunner()
    result = runner.invoke(app, ['status', '--cached', '--json'])

    assert result.exit_code == 0
    assert json.loads(result.output)['cached'] is True


def test_update_impl_only_builds_package_reconciler(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    installer = FakeInstaller()
    engine = FakeEngine()

    exit_code = update_impl(dry_run=True, installer=installer, engine=engine, root=tmp_path)

    assert exit_code == 0
    assert engine.calls == ['reporter', 'package']
    output = capsys.readouterr().out
    assert 'update mode' in output or 'update dry run' in output


def test_review_impl_resolves_extensions_before_packages_and_persists(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(candidates=['pkg-a'])
    engine.extension_reconciler = _FakeExtensionReconciler(candidates=['ext-a'])
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    order: list[str] = []

    class FakeResolver:
        def __init__(self, kind: str, decisions: list[dict[str, object]]) -> None:
            self.kind = kind
            self.decisions = decisions

        def resolve(self, candidates: object) -> list[dict[str, object]]:
            order.append(self.kind)
            return self.decisions

    import sysync.cli as cli_module

    original_web = cli_module.WebUndeclaredResolver
    original_ext_web = cli_module.WebExtensionUndeclaredResolver
    cli_module.WebUndeclaredResolver = lambda repo_root: FakeResolver(
        'packages', [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}]
    )
    cli_module.WebExtensionUndeclaredResolver = lambda repo_root: FakeResolver(
        'extensions', [{'extension_id': 'ext-a', 'action': 'remove'}]
    )
    cli_module.ensure_ui_server = lambda root: None
    cli_module.open_review_tab = lambda: None
    cli_module.shutdown_ui_server = lambda: order.append('shutdown')
    try:
        review_impl(root=tmp_path, only=None, engine=engine, store=store)
    finally:
        cli_module.WebUndeclaredResolver = original_web
        cli_module.WebExtensionUndeclaredResolver = original_ext_web

    assert order == ['extensions', 'packages', 'shutdown']
    assert store.load() == {
        'packages': [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}],
        'extensions': [{'extension_id': 'ext-a', 'action': 'remove'}],
        'updates': [],
        'extension_updates': [],
    }


def test_apply_impl_applies_persisted_decisions_without_reviewing(tmp_path: Path) -> None:
    engine = FakeEngine()
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save(
        {
            'packages': [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}],
            'extensions': [{'extension_id': 'ext-a', 'action': 'remove'}],
        }
    )
    installer = FakeInstaller()

    exit_code = apply_impl(root=tmp_path, only=None, installer=installer, engine=engine, store=store)

    assert exit_code == 0
    assert engine.extension_reconciler.calls == ['sync_declared', 'apply_decisions']
    assert engine.extension_reconciler.applied == [{'extension_id': 'ext-a', 'action': 'remove'}]
    assert engine.package_reconciler.applied == [{'package_id': 'pkg-a', 'state': 'undeclared', 'action': 'declare'}]
    assert engine.config_reconciler.calls == ['sync']
    assert store.load() == {'packages': [], 'extensions': [], 'updates': [], 'extension_updates': []}


def test_apply_impl_with_events_reporter_and_empty_store_reports_instead_of_blocking(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # `--events` is only ever driven by sysync-ui's own /api/apply/stream -- there is no
    # live CLI process waiting to be unblocked via a browser POST, so an empty store must
    # not fall into review_impl's blocking wait (that would hang forever with no output).
    class EventsEngine(FakeEngine):
        def make_reporter(self):
            self.calls.append('reporter')
            return _NdjsonReporter()

    engine = EventsEngine()
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    installer = FakeInstaller()

    exit_code = apply_impl(root=tmp_path, only=None, installer=installer, engine=engine, store=store)

    assert exit_code == 0
    assert engine.extension_reconciler.calls == ['sync_declared', 'apply_decisions']
    assert engine.package_reconciler.applied == []
    output = capsys.readouterr().out
    assert any(
        json.loads(line).get('name') == 'no staged decisions -- nothing to apply'
        for line in output.splitlines()
        if line.strip()
    )


def test_apply_impl_only_extensions_never_touches_package_or_config_reconciler(tmp_path: Path) -> None:
    engine = FakeEngine()
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [], 'extensions': [{'extension_id': 'ext-a', 'action': 'remove'}]})

    exit_code = apply_impl(root=tmp_path, only=Domain.extensions, installer=FakeInstaller(), engine=engine, store=store)

    assert exit_code == 0
    assert 'package' not in engine.calls
    assert 'config' not in engine.calls


def test_refresh_drift_view_snapshots_persists_empty_post_apply_package_inventory(tmp_path: Path) -> None:
    engine = FakeEngine()
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    _refresh_drift_view_snapshots(
        engine=engine,
        reporter=_FakeReporter(),
        store=store,
        config_root=tmp_path,
        profile_name='mac',
        only=Domain.packages,
    )

    payload = json.loads((tmp_path / '.local/latest-packages-view.json').read_text(encoding='utf-8'))
    assert payload['source'] == 'apply-refresh'
    assert payload['profile'] == 'mac'
    assert payload['items'] == []
    assert payload['known_ids'] == []


def test_refresh_update_view_snapshot_persists_empty_post_apply_package_inventory(tmp_path: Path) -> None:
    engine = FakeEngine()
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    _refresh_update_view_snapshot(
        engine=engine,
        reporter=_FakeReporter(),
        store=store,
        config_root=tmp_path,
        profile_name='mac',
        domain='packages',
    )

    payload = json.loads((tmp_path / '.local/latest-updates-view.json').read_text(encoding='utf-8'))
    assert payload['source'] == 'apply-updates-refresh'
    assert payload['profile'] == 'mac'
    assert payload['items'] == []


class _Candidate:
    def __init__(self, package_id: str, state: str) -> None:
        self.package_id = package_id
        self.state = state
        self.id = package_id
        self.supports_uninstall = False
        self.supports_machine_resolution = False


def test_decide_impl_records_an_allowed_decision(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(candidates=[_Candidate('agent', 'undeclared')])
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    decide_impl(domain=Domain.packages, item_id='agent', action='declare', owner_id=None, manifest_source=None, engine=engine, store=store)

    assert store.load()['packages'] == [{'package_id': 'agent', 'action': 'declare', 'state': 'undeclared'}]


def test_decide_impl_records_remove_for_a_correct_package(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(candidates=[_Candidate('ripgrep', 'correct')])
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    decide_impl(
        domain=Domain.packages,
        item_id='ripgrep',
        action='remove',
        owner_id=None,
        manifest_source=None,
        engine=engine,
        store=store,
    )

    assert store.load()['packages'] == [{'package_id': 'ripgrep', 'action': 'remove', 'state': 'correct'}]


def test_decide_impl_raises_value_error_for_disallowed_action(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(candidates=[_Candidate('agent', 'missing')])
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    with pytest.raises(ValueError, match='not allowed'):
        decide_impl(domain=Domain.packages, item_id='agent', action='declare', owner_id=None, manifest_source=None, engine=engine, store=store)


def test_cli_no_args_starts_web_ui_and_waits_for_ctrl_c(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    calls: list[str] = []
    runner = CliRunner()

    monkeypatch_targets = {
        'repo_root': cli_module.repo_root,
        'ensure_ui_server': cli_module.ensure_ui_server,
        'webbrowser': cli_module.webbrowser,
        'time': cli_module.time,
    }
    cli_module.repo_root = lambda: tmp_path

    def fake_ensure_ui_server(root) -> None:
        calls.append('ensure_ui_server')

    class FakeWebbrowser:
        def open(self, url: str) -> None:
            calls.append(f'open:{url}')

    class FakeTime:
        def sleep(self, seconds: float) -> None:
            raise KeyboardInterrupt

    cli_module.ensure_ui_server = fake_ensure_ui_server
    cli_module.webbrowser = FakeWebbrowser()
    cli_module.time = FakeTime()
    try:
        result = runner.invoke(app, [])
    finally:
        for name, original in monkeypatch_targets.items():
            setattr(cli_module, name, original)

    assert result.exit_code == 0
    assert calls == ['ensure_ui_server', f'open:{cli_module.UI_ORIGIN}']


def test_cli_no_args_help_still_works_for_a_named_subcommand() -> None:
    runner = CliRunner()

    result = runner.invoke(app, ['status', '--help'])

    assert result.exit_code == 0
    assert 'status' in result.output.lower()


def test_cli_help_lists_all_subcommands() -> None:
    runner = CliRunner()

    result = runner.invoke(app, ['--help'])

    assert result.exit_code == 0
    for command in ('status', 'review', 'apply', 'decide', 'decisions', 'update'):
        assert command in result.output


def test_decisions_command_prints_staged_decisions_as_json(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    original = cli_module.sysync_config_root
    cli_module.sysync_config_root = lambda: tmp_path
    store = DecisionStore(path=default_decisions_path(tmp_path))
    store.save({'packages': [{'package_id': 'agent', 'state': 'undeclared', 'action': 'declare'}], 'extensions': []})

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['decisions', '--json'])
    finally:
        cli_module.sysync_config_root = original

    assert result.exit_code == 0
    assert json.loads(result.output) == {
        'packages': [{'package_id': 'agent', 'state': 'undeclared', 'action': 'declare'}],
        'extensions': [],
        'updates': [],
        'extension_updates': [],
    }


def test_cli_rejects_unknown_arguments() -> None:
    runner = CliRunner()

    result = runner.invoke(app, ['status', '--wat'])

    assert result.exit_code != 0


def test_ensure_repo_root_on_sys_path_prepends_missing_repo_root(tmp_path: Path) -> None:
    root_str = str(tmp_path)
    if root_str in sys.path:
        sys.path.remove(root_str)

    ensure_repo_root_on_sys_path(tmp_path)

    assert sys.path[0] == root_str


def test_repo_root_points_at_repo_root() -> None:
    root = repo_root()

    assert (root / 'config').exists()
    assert (root / 'projects').exists()


def test_cli_reporter_prints_skipped_config_task() -> None:
    output = StringIO()
    reporter = _CliReporter(Console(file=output, force_terminal=False, color_system=None, width=120))

    reporter.on_config_task_skipped('tailscale', 'requires sudo')

    rendered = output.getvalue()
    assert 'tailscale' in rendered
    assert 'requires sudo' in rendered


def test_json_reporter_prints_skipped_config_task(capsys: pytest.CaptureFixture[str]) -> None:
    from sysync.cli import _JsonReporter

    reporter = _JsonReporter()
    reporter.on_config_task_skipped('tailscale', 'requires sudo')

    output = json.loads(capsys.readouterr().out.strip())
    assert output == {'event': 'config_task_skipped', 'task': 'tailscale', 'reason': 'requires sudo'}


def test_cli_reporter_prints_config_summary(capsys: pytest.CaptureFixture[str]) -> None:
    output = StringIO()
    reporter = _CliReporter(Console(file=output, force_terminal=False, color_system=None, width=120))

    reporter.initial_status(
        domain_statuses={
            'packages': {'has_drift': False},
            'configure': {
                'has_drift': True,
                'tasks': [
                    {'name': 'sym', 'needs_run': True, 'has_checklist': False},
                    {'name': 'firefox', 'needs_run': False, 'has_checklist': True},
                ],
            },
        },
    )

    rendered = output.getvalue()
    assert 'automation pending' in rendered
    assert 'sym' in rendered
    assert 'manual follow-up' in rendered
    assert 'firefox' in rendered


def test_cli_reporter_prints_package_action_plan(capsys: pytest.CaptureFixture[str]) -> None:
    output = StringIO()
    reporter = _CliReporter(Console(file=output, force_terminal=False, color_system=None, width=120))

    reporter.initial_status(
        domain_statuses={
            'packages': {
                'has_drift': True,
                'report': {
                    'summary': {
                        'correct': 1,
                        'missing': 0,
                        'wrong_source': 0,
                        'multi_source': 0,
                        'undeclared': 1,
                        'skipped': 0,
                    },
                    'items': [
                        {'id': 'stow', 'state': 'undeclared', 'desired_source': None, 'matched_sources': ['brew']},
                    ],
                },
                'actions': [
                    {'kind': 'uninstall', 'source': 'brew', 'package_id': 'stow', 'channel': 'formula'},
                    {'kind': 'install', 'source': 'brew', 'package_id': 'uv', 'channel': 'formula'},
                ],
            },
            'configure': {'has_drift': False, 'tasks': []},
        },
    )

    rendered = output.getvalue()
    assert 'current drift' in rendered
    assert 'package plan' in rendered
    assert 'uninstall action(s)' in rendered
    assert 'stow' in rendered
    assert 'uv' in rendered
    assert 'undeclared' in rendered


def test_cli_reporter_prints_extension_table_with_presence_columns() -> None:
    output = StringIO()
    reporter = _CliReporter(Console(file=output, force_terminal=False, color_system=None, width=120))

    reporter.initial_status(
        domain_statuses={
            'packages': {'has_drift': False},
            'configure': {'has_drift': False, 'tasks': []},
            'extensions': {
                'has_drift': True,
                'summary': {
                    'correct': 0,
                    'missing': 1,
                    'outdated': 0,
                    'cache_missing': 0,
                    'undeclared': 1,
                    'unresolvable': 0,
                },
                'items': [
                    {
                        'id': 'esbenp.prettier-vscode',
                        'name': 'Prettier',
                        'state': 'missing',
                        'manifest_present': True,
                        'installed_present': False,
                        'cache_present': False,
                        'action': 'download+install',
                    },
                    {
                        'id': 'extra.ext',
                        'name': None,
                        'state': 'undeclared',
                        'manifest_present': False,
                        'installed_present': True,
                        'cache_present': True,
                        'action': 'remove',
                    },
                ],
            },
        },
    )

    rendered = output.getvalue()
    assert 'extensions' in rendered
    assert 'Prettier' in rendered
    assert 'esbenp.prettier-vscode' not in rendered
    assert 'download+install' in rendered
    assert 'remove' in rendered


def test_cli_reporter_only_prints_package_action_on_result_not_start(capsys: pytest.CaptureFixture[str]) -> None:
    output = StringIO()
    reporter = _CliReporter(Console(file=output, force_terminal=False, color_system=None, width=120))

    reporter.on_package_action({'kind': 'install', 'source': 'brew', 'package_id': 'stow', 'phase': 'start'})
    assert output.getvalue() == ''

    reporter.on_package_action({'kind': 'install', 'source': 'brew', 'package_id': 'stow', 'phase': 'success'})
    rendered = output.getvalue()
    assert 'applied package action' in rendered
    assert 'stow' in rendered


def test_ndjson_reporter_prints_one_json_line_per_package_action(capsys: pytest.CaptureFixture[str]) -> None:
    reporter = _NdjsonReporter()

    reporter.on_package_action({'kind': 'install', 'source': 'brew', 'package_id': 'stow', 'phase': 'start'})
    reporter.on_package_action({'kind': 'install', 'source': 'brew', 'package_id': 'stow', 'phase': 'success'})
    reporter.on_extension_action({'kind': 'add', 'extension_id': 'foo.bar', 'phase': 'start'})
    reporter.on_config_task('sym', 'echo hi')
    reporter.on_config_task_skipped('tailscale', 'requires sudo')

    lines = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert lines == [
        {'event': 'package_action', 'kind': 'install', 'source': 'brew', 'package_id': 'stow', 'phase': 'start'},
        {'event': 'package_action', 'kind': 'install', 'source': 'brew', 'package_id': 'stow', 'phase': 'success'},
        {'event': 'extension_action', 'kind': 'add', 'extension_id': 'foo.bar', 'phase': 'start'},
        {'event': 'config_task', 'task': 'sym', 'command': 'echo hi'},
        {'event': 'config_task_skipped', 'task': 'tailscale', 'reason': 'requires sudo'},
    ]


def test_candidates_command_prints_pending_candidates_as_json(tmp_path: Path) -> None:
    import sysync.cli as cli_module
    from sysync.manifest_editing import PackageDescriptor, ResolutionCandidate

    candidate = ResolutionCandidate(
        package_id='stow',
        state='undeclared',
        manifest=PackageDescriptor(source=None),
        detected=PackageDescriptor(source='brew', channel='formula'),
        target=PackageDescriptor(source='brew', channel='formula'),
        supports_uninstall=True,
    )
    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(candidates=[candidate], known_ids=['audible', 'stow'])

    monkeypatch_targets = {
        'repo_root': cli_module.repo_root,
        'sysync_config_root': cli_module.sysync_config_root,
        '_resolve_profile': cli_module._resolve_profile,
        'SyncEngine': cli_module.SyncEngine,
    }
    cli_module.repo_root = lambda: tmp_path
    cli_module.sysync_config_root = lambda: tmp_path / 'config-root'
    cli_module._resolve_profile = lambda config_root, profile, *, required: type('P', (), {'name': 'mac'})()
    cli_module.SyncEngine = lambda root, config_root, profile, **kwargs: engine

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['candidates', '--domain', 'packages', '--json'])
    finally:
        for name, original in monkeypatch_targets.items():
            setattr(cli_module, name, original)

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload == {
        'items': [
            {
                'package_id': 'stow',
                'state': 'undeclared',
                'manifest': {},
                'detected': {'source': 'brew', 'channel': 'formula'},
                'target': {'source': 'brew', 'channel': 'formula'},
                'supports_machine_resolution': False,
                'supports_uninstall': True,
                'display_name': None,
                'description': None,
                'reason': None,
                'doc_url': None,
                'changelog_url': None,
                'manifest_label': 'missing',
                'detected_label': 'brew:formula',
            }
        ],
        'known_ids': ['audible', 'stow'],
    }


def test_candidates_command_with_events_streams_source_checks_then_candidates(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(candidates=[])

    monkeypatch_targets = {
        'repo_root': cli_module.repo_root,
        'sysync_config_root': cli_module.sysync_config_root,
        '_resolve_profile': cli_module._resolve_profile,
        'SyncEngine': cli_module.SyncEngine,
    }
    cli_module.repo_root = lambda: tmp_path
    cli_module.sysync_config_root = lambda: tmp_path / 'config-root'
    cli_module._resolve_profile = lambda config_root, profile, *, required: type(
        'P', (), {'name': 'mac', 'platform': 'mac'}
    )()
    cli_module.SyncEngine = lambda root, config_root, profile, **kwargs: engine

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['candidates', '--domain', 'packages', '--events'])
    finally:
        for name, original in monkeypatch_targets.items():
            setattr(cli_module, name, original)

    assert result.exit_code == 0
    lines = [json.loads(line) for line in result.output.strip().splitlines()]
    assert lines[0]['event'] == 'sources'
    assert {item['id'] for item in lines[0]['items']} >= {'brew', 'cask', 'npm'}
    assert lines[1:] == [
        {'event': 'source_checked', 'source': 'fake-source'},
        {'event': 'candidates', 'items': [], 'known_ids': []},
    ]


def test_candidates_command_all_uses_package_inventory(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(candidates=[], known_ids=['ripgrep'])
    monkeypatch_targets = {
        'repo_root': cli_module.repo_root,
        'sysync_config_root': cli_module.sysync_config_root,
        '_resolve_profile': cli_module._resolve_profile,
        'SyncEngine': cli_module.SyncEngine,
    }
    cli_module.repo_root = lambda: tmp_path
    cli_module.sysync_config_root = lambda: tmp_path / 'config-root'
    cli_module._resolve_profile = lambda config_root, profile, *, required: type('P', (), {'name': 'mac'})()
    cli_module.SyncEngine = lambda root, config_root, profile, **kwargs: engine

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['candidates', '--domain', 'packages', '--json', '--all'])
    finally:
        for name, original in monkeypatch_targets.items():
            setattr(cli_module, name, original)

    assert result.exit_code == 0
    assert engine.package_reconciler.calls == ['inventory_candidates_with_known_ids']


def test_candidates_command_with_events_for_extensions_emits_cursor_source(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    engine = FakeEngine()
    monkeypatch_targets = {
        'repo_root': cli_module.repo_root,
        'sysync_config_root': cli_module.sysync_config_root,
        '_resolve_profile': cli_module._resolve_profile,
        'SyncEngine': cli_module.SyncEngine,
    }
    cli_module.repo_root = lambda: tmp_path
    cli_module.sysync_config_root = lambda: tmp_path / 'config-root'
    cli_module._resolve_profile = lambda config_root, profile, *, required: None
    cli_module.SyncEngine = lambda root, config_root, profile, **kwargs: engine

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['candidates', '--domain', 'extensions', '--events'])
    finally:
        for name, original in monkeypatch_targets.items():
            setattr(cli_module, name, original)

    assert result.exit_code == 0
    lines = [json.loads(line) for line in result.output.strip().splitlines()]
    assert lines[0] == {'event': 'sources', 'items': [{'id': 'cursor', 'label': 'cursor · installed'}]}
    assert lines[1] == {'event': 'source_checked', 'source': 'cursor'}
    assert lines[2] == {'event': 'candidates', 'items': []}


def test_candidates_command_all_uses_extension_inventory(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    engine = FakeEngine()
    monkeypatch_targets = {
        'repo_root': cli_module.repo_root,
        'sysync_config_root': cli_module.sysync_config_root,
        '_resolve_profile': cli_module._resolve_profile,
        'SyncEngine': cli_module.SyncEngine,
    }
    cli_module.repo_root = lambda: tmp_path
    cli_module.sysync_config_root = lambda: tmp_path / 'config-root'
    cli_module._resolve_profile = lambda config_root, profile, *, required: None
    cli_module.SyncEngine = lambda root, config_root, profile, **kwargs: engine

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['candidates', '--domain', 'extensions', '--json', '--all'])
    finally:
        for name, original in monkeypatch_targets.items():
            setattr(cli_module, name, original)

    assert result.exit_code == 0
    assert engine.extension_reconciler.calls == ['inventory_items']


class _UpdateCandidate:
    def __init__(self, package_id: str) -> None:
        self.package_id = package_id
        self.current_version = '1.0.0'
        self.latest_version = '2.0.0'

    def to_dict(self) -> dict[str, object]:
        return {
            'package_id': self.package_id,
            'source': 'brew',
            'channel': 'formula',
            'app_id': None,
            'current_version': '1.0.0',
            'latest_version': '2.0.0',
            'display_name': None,
            'reason': None,
            'doc_url': None,
        }


def test_decide_impl_records_an_update_decision(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(update_candidates=[_UpdateCandidate('ripgrep')])
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    decide_impl(domain=DecideDomain.updates, item_id='ripgrep', action='skip', owner_id=None, manifest_source=None, engine=engine, store=store)

    assert store.load()['updates'] == [{'package_id': 'ripgrep', 'action': 'skip'}]


def test_decide_impl_records_an_extension_update_decision(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.extension_reconciler = _FakeExtensionReconciler(
        update_candidates=[_UpdateCandidate('esbenp.prettier-vscode')]
    )
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    decide_impl(
        domain=DecideDomain.extension_updates,
        item_id='esbenp.prettier-vscode',
        action='skip',
        owner_id=None,
        manifest_source=None,
        engine=engine,
        store=store,
    )

    assert store.load()['extension_updates'] == [{'package_id': 'esbenp.prettier-vscode', 'action': 'skip'}]


def test_apply_updates_impl_extensions_domain_does_not_touch_package_updates(tmp_path: Path) -> None:
    engine = FakeEngine()
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save(
        {
            'packages': [],
            'extensions': [],
            'updates': [{'package_id': 'wezterm', 'action': 'skip'}],
            'extension_updates': [{'package_id': 'esbenp.prettier-vscode', 'action': 'skip'}],
        }
    )

    exit_code = apply_updates_impl(
        root=tmp_path, installer=FakeInstaller(), engine=engine, store=store, domain='extensions'
    )

    assert exit_code == 0
    assert engine.package_reconciler.calls == []
    assert engine.extension_reconciler.calls == ['apply_updates']
    assert engine.extension_reconciler.applied_updates == [
        {'package_id': 'esbenp.prettier-vscode', 'action': 'skip'}
    ]
    assert store.load()['extension_updates'] == []
    assert store.load()['updates'] == [{'package_id': 'wezterm', 'action': 'skip'}]


def test_decide_impl_rejects_disallowed_action_for_updates(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(update_candidates=[_UpdateCandidate('ripgrep')])
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    with pytest.raises(ValueError, match='not allowed'):
        decide_impl(domain=DecideDomain.updates, item_id='ripgrep', action='declare', owner_id=None, manifest_source=None, engine=engine, store=store)


def test_decide_impl_journals_rejected_action(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(update_candidates=[_UpdateCandidate('ripgrep')])
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')

    with pytest.raises(ValueError, match='not allowed'):
        decide_impl(
            domain=DecideDomain.updates,
            item_id='ripgrep',
            action='declare',
            owner_id=None,
            manifest_source=None,
            engine=engine,
            store=store,
            journal=journal,
        )

    errors = [event for event in journal.read_all() if event['event'] == 'error']
    assert len(errors) == 1
    assert errors[0]['kind'] == 'decide'
    assert errors[0]['item_id'] == 'ripgrep'


def test_apply_updates_impl_applies_non_skipped_and_clears_store(tmp_path: Path) -> None:
    engine = FakeEngine()
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.save({'packages': [], 'extensions': [], 'updates': [{'package_id': 'wezterm', 'action': 'skip'}]})

    exit_code = apply_updates_impl(root=tmp_path, installer=FakeInstaller(), engine=engine, store=store)

    assert exit_code == 0
    assert engine.package_reconciler.calls == ['apply_updates']
    assert engine.package_reconciler.applied_updates == [{'package_id': 'wezterm', 'action': 'skip'}]
    assert store.load()['updates'] == []


def test_apply_updates_impl_with_events_reporter_announces_phase(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    class EventsEngine(FakeEngine):
        def make_reporter(self):
            self.calls.append('reporter')
            return _NdjsonReporter()

    engine = EventsEngine()
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    exit_code = apply_updates_impl(root=tmp_path, installer=FakeInstaller(), engine=engine, store=store)

    assert exit_code == 0
    output = capsys.readouterr().out
    assert any(
        json.loads(line).get('name') == 'checking for updates' for line in output.splitlines() if line.strip()
    )


def test_updates_command_prints_pending_update_candidates_as_json(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(update_candidates=[_UpdateCandidate('ripgrep')])

    monkeypatch_targets = {
        'repo_root': cli_module.repo_root,
        'sysync_config_root': cli_module.sysync_config_root,
        '_resolve_profile': cli_module._resolve_profile,
        'SyncEngine': cli_module.SyncEngine,
    }
    cli_module.repo_root = lambda: tmp_path
    cli_module.sysync_config_root = lambda: tmp_path / 'config-root'
    cli_module._resolve_profile = lambda config_root, profile, *, required: type('P', (), {'name': 'mac'})()
    cli_module.SyncEngine = lambda root, config_root, profile, **kwargs: engine

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['updates', '--json'])
    finally:
        for name, original in monkeypatch_targets.items():
            setattr(cli_module, name, original)

    assert result.exit_code == 0
    assert engine.package_reconciler.calls == ['pending_updates']
    assert json.loads(result.output) == [
        {
            'package_id': 'ripgrep',
            'source': 'brew',
            'channel': 'formula',
            'app_id': None,
            'current_version': '1.0.0',
            'latest_version': '2.0.0',
            'display_name': None,
            'reason': None,
            'doc_url': None,
        }
    ]


def test_updates_command_all_uses_package_inventory(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(update_candidates=[])
    monkeypatch_targets = {
        'repo_root': cli_module.repo_root,
        'sysync_config_root': cli_module.sysync_config_root,
        '_resolve_profile': cli_module._resolve_profile,
        'SyncEngine': cli_module.SyncEngine,
    }
    cli_module.repo_root = lambda: tmp_path
    cli_module.sysync_config_root = lambda: tmp_path / 'config-root'
    cli_module._resolve_profile = lambda config_root, profile, *, required: type('P', (), {'name': 'mac'})()
    cli_module.SyncEngine = lambda root, config_root, profile, **kwargs: engine

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['updates', '--json', '--all'])
    finally:
        for name, original in monkeypatch_targets.items():
            setattr(cli_module, name, original)

    assert result.exit_code == 0
    assert engine.package_reconciler.calls == ['inventory_updates']


def test_updates_command_with_events_streams_source_checks_then_candidates(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    engine = FakeEngine()
    engine.package_reconciler = _FakePackageReconciler(update_candidates=[])

    monkeypatch_targets = {
        'repo_root': cli_module.repo_root,
        'sysync_config_root': cli_module.sysync_config_root,
        '_resolve_profile': cli_module._resolve_profile,
        'SyncEngine': cli_module.SyncEngine,
    }
    cli_module.repo_root = lambda: tmp_path
    cli_module.sysync_config_root = lambda: tmp_path / 'config-root'
    cli_module._resolve_profile = lambda config_root, profile, *, required: type(
        'P', (), {'name': 'mac', 'platform': 'mac'}
    )()
    cli_module.SyncEngine = lambda root, config_root, profile, **kwargs: engine

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['updates', '--events'])
    finally:
        for name, original in monkeypatch_targets.items():
            setattr(cli_module, name, original)

    assert result.exit_code == 0
    lines = [json.loads(line) for line in result.output.strip().splitlines()]
    assert lines[0]['event'] == 'sources'
    assert any(item['id'] == 'detect:brew' for item in lines[0]['items'])
    assert any(item['id'] == 'outdated:ios' for item in lines[0]['items'])
    assert lines[1:] == [
        {'event': 'source_checked', 'source': 'fake-source'},
        {'event': 'candidates', 'items': []},
    ]


def test_apply_updates_impl_forwards_log_writer_to_reconciler(tmp_path: Path) -> None:
    engine = FakeEngine()
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    log_writer = UpdateLogWriter(path=tmp_path / 'update-log.jsonl')

    apply_updates_impl(root=tmp_path, installer=FakeInstaller(), engine=engine, store=store, log_writer=log_writer)

    assert engine.package_reconciler.log_writer is log_writer


def test_updates_log_command_prints_entries_as_json(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    original = cli_module.sysync_config_root
    cli_module.sysync_config_root = lambda: tmp_path
    writer = UpdateLogWriter(path=default_update_log_path(tmp_path))
    writer.append({'package_id': 'ripgrep', 'from_version': '13.0.0', 'to_version': '14.0.0', 'outcome': 'success'})

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['updates-log', '--json'])
    finally:
        cli_module.sysync_config_root = original

    assert result.exit_code == 0
    assert json.loads(result.output) == [
        {'package_id': 'ripgrep', 'from_version': '13.0.0', 'to_version': '14.0.0', 'outcome': 'success'}
    ]


def test_updates_log_command_respects_limit(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    original = cli_module.sysync_config_root
    cli_module.sysync_config_root = lambda: tmp_path
    writer = UpdateLogWriter(path=default_update_log_path(tmp_path))
    writer.append({'package_id': 'ripgrep'})
    writer.append({'package_id': 'wezterm'})

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['updates-log', '--json', '--limit', '1'])
    finally:
        cli_module.sysync_config_root = original

    assert result.exit_code == 0
    assert json.loads(result.output) == [{'package_id': 'wezterm'}]


def test_updates_seed_impl_adds_defaults_for_ids_without_a_decision(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    added = updates_seed_impl(ids=['ripgrep', 'wezterm'], store=store)

    assert added == 2
    assert store.load()['updates'] == [
        {'package_id': 'ripgrep', 'action': 'update'},
        {'package_id': 'wezterm', 'action': 'update'},
    ]


def test_updates_seed_impl_does_not_overwrite_an_existing_decision(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')
    store.add_decision('updates', {'package_id': 'ripgrep', 'action': 'skip'})

    added = updates_seed_impl(ids=['ripgrep', 'wezterm'], store=store)

    assert added == 1
    assert store.load()['updates'] == [
        {'package_id': 'ripgrep', 'action': 'skip'},
        {'package_id': 'wezterm', 'action': 'update'},
    ]


def test_updates_seed_impl_is_idempotent(tmp_path: Path) -> None:
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    updates_seed_impl(ids=['ripgrep'], store=store)
    added_again = updates_seed_impl(ids=['ripgrep'], store=store)

    assert added_again == 0
    assert store.load()['updates'] == [{'package_id': 'ripgrep', 'action': 'update'}]


def test_updates_seed_command_reports_how_many_were_added(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    original = cli_module.sysync_config_root
    cli_module.sysync_config_root = lambda: tmp_path

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['updates-seed', '--ids', 'ripgrep,wezterm'])
    finally:
        cli_module.sysync_config_root = original

    assert result.exit_code == 0
    assert 'seeded 2' in result.output
    store = DecisionStore(path=default_decisions_path(tmp_path))
    assert {row['package_id'] for row in store.load()['updates']} == {'ripgrep', 'wezterm'}


def test_apply_updates_impl_forwards_include_manual_ids(tmp_path: Path) -> None:
    engine = FakeEngine()
    store = DecisionStore(path=tmp_path / 'decisions.yaml')

    apply_updates_impl(
        root=tmp_path,
        installer=FakeInstaller(),
        engine=engine,
        store=store,
        include_manual_ids=frozenset({'displaylink'}),
    )

    assert engine.package_reconciler.include_manual_ids == frozenset({'displaylink'})


def test_apply_updates_command_passes_include_flag_to_reconciler(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    engine = FakeEngine()

    monkeypatch_targets = {
        'repo_root': cli_module.repo_root,
        'sysync_config_root': cli_module.sysync_config_root,
        '_resolve_profile': cli_module._resolve_profile,
        'SyncEngine': cli_module.SyncEngine,
        '_real_installer': cli_module._real_installer,
    }
    cli_module.repo_root = lambda: tmp_path
    cli_module.sysync_config_root = lambda: tmp_path / 'config-root'
    cli_module._resolve_profile = lambda config_root, profile, *, required: object()
    cli_module.SyncEngine = lambda root, config_root, profile, **kwargs: engine
    cli_module._real_installer = lambda: FakeInstaller()

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['apply-updates', '--include', 'displaylink'])
    finally:
        for name, original in monkeypatch_targets.items():
            setattr(cli_module, name, original)

    assert result.exit_code == 0
    assert engine.package_reconciler.include_manual_ids == frozenset({'displaylink'})


def test_journal_runs_and_summary_commands_read_local_state(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    original = cli_module.sysync_config_root
    cli_module.sysync_config_root = lambda: tmp_path
    journal = JournalWriter(path=default_journal_path(tmp_path))
    journal.append({'run_id': 'r1', 'event': 'run_started', 'kind': 'apply'})
    journal.append(
        {
            'run_id': 'r1',
            'event': 'action_finished',
            'kind': 'apply',
            'domain': 'packages',
            'item_id': 'windows-app',
            'action': 'uninstall',
            'outcome': 'failure',
            'error': 'cask leftover',
        }
    )
    journal.append({'run_id': 'r1', 'event': 'run_finished', 'kind': 'apply', 'exit_code': 1})
    StatusCacheWriter(path=default_status_cache_path(tmp_path)).write(
        {
            'generated_at': 'cached-at',
            'domain_statuses': {
                'packages': {
                    'has_drift': True,
                    'report': {'summary': {'undeclared': 1}, 'items': []},
                    'undeclared_candidates': [{'package_id': 'hello', 'state': 'undeclared'}],
                }
            },
        }
    )
    DecisionStore(path=default_decisions_path(tmp_path)).save(
        {'packages': [{'package_id': 'windows-app', 'action': 'uninstall'}]}
    )

    runner = CliRunner()
    try:
        journal_result = runner.invoke(app, ['journal', '--json', '--kind', 'apply'])
        runs_result = runner.invoke(app, ['runs', '--json', '--last'])
        summary_result = runner.invoke(app, ['summary', '--json'])
    finally:
        cli_module.sysync_config_root = original

    assert journal_result.exit_code == 0
    assert [event['event'] for event in json.loads(journal_result.output)] == [
        'run_started',
        'action_finished',
        'run_finished',
    ]
    assert runs_result.exit_code == 0
    last = json.loads(runs_result.output)
    assert last['exit_code'] == 1
    assert last['actions'][0]['error'] == 'cask leftover'
    assert summary_result.exit_code == 0
    summary = json.loads(summary_result.output)
    assert summary['cached_at'] == 'cached-at'
    assert summary['packages']['items'][0]['package_id'] == 'hello'
    assert summary['decisions']['packages'][0]['package_id'] == 'windows-app'
    assert summary['last_run']['exit_code'] == 1
    assert summary['recent_errors'] == []


def test_log_error_command_appends_to_journal(tmp_path: Path) -> None:
    import sysync.cli as cli_module

    original = cli_module.sysync_config_root
    cli_module.sysync_config_root = lambda: tmp_path
    runner = CliRunner()
    try:
        result = runner.invoke(
            app, ['log-error', '--kind', 'ui', '--source', 'window.onerror', '--message', 'boom']
        )
    finally:
        cli_module.sysync_config_root = original

    assert result.exit_code == 0
    events = JournalWriter(path=default_journal_path(tmp_path)).read_all()
    assert events[0]['event'] == 'error'
    assert events[0]['kind'] == 'ui'
    assert events[0]['message'] == 'boom'


def test_view_command_reads_latest_updates_snapshot(tmp_path: Path) -> None:
    import sysync.cli as cli_module
    from sysync.view_snapshot import default_updates_view_path, write_updates_view

    original = cli_module.sysync_config_root
    cli_module.sysync_config_root = lambda: tmp_path
    write_updates_view(
        path=default_updates_view_path(tmp_path),
        candidates=[
            {
                'package_id': 'ripgrep',
                'current_version': '13.0.0',
                'latest_version': '14.0.0',
                'requires_manual_update': False,
            }
        ],
        update_decisions=[{'package_id': 'ripgrep', 'action': 'skip'}],
        source='updates',
        profile='mac',
    )

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['view', '--domain', 'updates', '--profile', 'mac', '--json'])
    finally:
        cli_module.sysync_config_root = original

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload['items'][0]['package_id'] == 'ripgrep'
    assert payload['items'][0]['current_version'] == '13.0.0'
    assert payload['items'][0]['latest_version'] == '14.0.0'
    assert payload['items'][0]['action'] == 'skip'


def test_view_command_reads_latest_packages_snapshot(tmp_path: Path) -> None:
    import sysync.cli as cli_module
    from sysync.view_snapshot import default_packages_view_path, write_packages_view

    original = cli_module.sysync_config_root
    cli_module.sysync_config_root = lambda: tmp_path
    write_packages_view(
        path=default_packages_view_path(tmp_path),
        candidates=[{'package_id': 'hello', 'state': 'undeclared', 'detected_label': 'manual'}],
        package_decisions=[{'package_id': 'hello', 'state': 'undeclared', 'action': 'uninstall'}],
        known_ids=['hello', 'ripgrep'],
        source='candidates',
        profile='mac',
    )

    runner = CliRunner()
    try:
        result = runner.invoke(app, ['view', '--domain', 'packages', '--profile', 'mac', '--json'])
    finally:
        cli_module.sysync_config_root = original

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload['domain'] == 'packages'
    assert payload['items'][0]['package_id'] == 'hello'
    assert payload['items'][0]['action'] == 'uninstall'
    assert payload['known_ids'] == ['hello', 'ripgrep']
