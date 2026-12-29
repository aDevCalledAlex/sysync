from __future__ import annotations

from pathlib import Path
import sys


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.journal import (
    JournalWriter,
    JournalingUpdateLogWriter,
    default_journal_path,
    last_run,
    project_runs,
    project_summary,
    recent_errors,
)
from sysync.update_log import UpdateLogWriter


def test_default_journal_path_lives_under_local_state(tmp_path: Path) -> None:
    assert default_journal_path(tmp_path) == tmp_path / '.local/journal.jsonl'


def test_append_then_read_all_round_trips_in_order(tmp_path: Path) -> None:
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')

    journal.append({'run_id': 'aaa', 'event': 'run_started', 'kind': 'apply'})
    journal.append({'run_id': 'aaa', 'event': 'run_finished', 'kind': 'apply', 'exit_code': 1})

    events = journal.read_all()
    assert [event['event'] for event in events] == ['run_started', 'run_finished']
    assert all('ts' in event for event in events)


def test_append_error_and_append_exception_write_error_events(tmp_path: Path) -> None:
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')
    journal.append_error(kind='ui', source='window.onerror', message='boom')
    try:
        raise ValueError('no candidate')
    except ValueError as exc:
        journal.append_exception(exc, kind='decide', source='decide')

    events = journal.read_all()
    assert events[0]['event'] == 'error'
    assert events[0]['kind'] == 'ui'
    assert events[0]['message'] == 'boom'
    assert events[1]['event'] == 'error'
    assert events[1]['kind'] == 'decide'
    assert 'ValueError: no candidate' in str(events[1]['message'])
    assert 'Traceback' in str(events[1]['stack'])
    assert recent_errors(events) == events


def test_project_runs_groups_actions_and_records_failure_error(tmp_path: Path) -> None:
    events = [
        {'ts': '1', 'run_id': 'r1', 'event': 'run_started', 'kind': 'apply'},
        {
            'ts': '2',
            'run_id': 'r1',
            'event': 'action_started',
            'kind': 'apply',
            'domain': 'packages',
            'item_id': 'windows-app',
            'action': 'uninstall',
            'source': 'brew',
        },
        {
            'ts': '3',
            'run_id': 'r1',
            'event': 'action_finished',
            'kind': 'apply',
            'domain': 'packages',
            'item_id': 'windows-app',
            'action': 'uninstall',
            'outcome': 'failure',
            'error': 'Error: Cask windows-app is not installed.',
        },
        {'ts': '4', 'run_id': 'r1', 'event': 'run_finished', 'kind': 'apply', 'exit_code': 1},
    ]

    runs = project_runs(events)
    assert len(runs) == 1
    run = runs[0]
    assert run['run_id'] == 'r1'
    assert run['kind'] == 'apply'
    assert run['exit_code'] == 1
    assert run['actions'] == [
        {
            'item_id': 'windows-app',
            'action': 'uninstall',
            'domain': 'packages',
            'outcome': 'failure',
            'error': 'Error: Cask windows-app is not installed.',
            'source': 'brew',
        }
    ]


def test_project_runs_keeps_exact_version_change() -> None:
    events = [
        {'ts': '1', 'run_id': 'r1', 'event': 'run_started', 'kind': 'apply-updates'},
        {
            'ts': '2',
            'run_id': 'r1',
            'event': 'action_started',
            'kind': 'apply-updates',
            'item_id': 'ripgrep',
            'action': 'update',
            'from_version': '13.0.0',
        },
        {
            'ts': '3',
            'run_id': 'r1',
            'event': 'action_finished',
            'kind': 'apply-updates',
            'item_id': 'ripgrep',
            'action': 'update',
            'outcome': 'success',
            'from_version': '13.0.0',
            'to_version': '14.1.1',
        },
        {'ts': '4', 'run_id': 'r1', 'event': 'run_finished', 'kind': 'apply-updates', 'exit_code': 0},
    ]

    run = project_runs(events)[0]
    assert run['actions'][0]['from_version'] == '13.0.0'
    assert run['actions'][0]['to_version'] == '14.1.1'


def test_last_run_can_filter_by_kind() -> None:
    events = [
        {'ts': '1', 'run_id': 'u1', 'event': 'run_started', 'kind': 'apply-updates'},
        {'ts': '2', 'run_id': 'u1', 'event': 'run_finished', 'kind': 'apply-updates', 'exit_code': 0},
        {'ts': '3', 'run_id': 'a1', 'event': 'run_started', 'kind': 'apply'},
        {'ts': '4', 'run_id': 'a1', 'event': 'run_finished', 'kind': 'apply', 'exit_code': 1},
    ]

    assert last_run(events)['run_id'] == 'a1'
    assert last_run(events, kind='apply-updates')['run_id'] == 'u1'


def test_journaling_update_log_writer_dual_writes(tmp_path: Path) -> None:
    update_log = UpdateLogWriter(path=tmp_path / 'update-log.jsonl')
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')
    writer = JournalingUpdateLogWriter(inner=update_log, journal=journal)

    writer.append(
        {
            'run_id': 'u1',
            'package_id': 'ripgrep',
            'source': 'brew',
            'from_version': '13',
            'to_version': '14',
            'outcome': 'failure',
            'error': 'bottle locked',
        }
    )

    assert update_log.read_all()[0]['package_id'] == 'ripgrep'
    event = journal.read_all()[0]
    assert event['event'] == 'action_finished'
    assert event['item_id'] == 'ripgrep'
    assert event['outcome'] == 'failure'
    assert event['error'] == 'bottle locked'


def test_project_summary_is_exception_report_plus_last_run() -> None:
    cache = {
        'generated_at': '2026-08-15T13:59:34+00:00',
        'domain_statuses': {
            'packages': {
                'has_drift': True,
                'report': {
                    'summary': {'correct': 111, 'undeclared': 2, 'missing': 0, 'wrong_source': 0},
                    'items': [
                        {'id': 'go', 'state': 'correct'},
                        {'id': 'hello', 'state': 'undeclared'},
                    ],
                },
                'undeclared_candidates': [
                    {'package_id': 'hello', 'state': 'undeclared', 'detected': {'source': 'manual', 'path': '/tmp/hello'}},
                ],
            },
            'configure': {
                'has_drift': True,
                'tasks': [
                    {'name': 'sym', 'needs_run': True},
                    {'name': 'fish', 'needs_run': False},
                ],
            },
            'extensions': {
                'has_drift': True,
                'summary': {'correct': 1, 'undeclared': 1, 'outdated': 0},
                'items': [
                    {'id': 'keep.me', 'state': 'correct'},
                    {'id': 'golang.go', 'state': 'undeclared'},
                    {'id': 'anysphere.x', 'state': 'preinstalled'},
                ],
            },
        },
    }
    events = [
        {'ts': '1', 'run_id': 'r1', 'event': 'run_started', 'kind': 'apply'},
        {'ts': '2', 'run_id': 'r1', 'event': 'run_finished', 'kind': 'apply', 'exit_code': 1},
    ]

    summary = project_summary(
        cache=cache,
        decisions={'packages': [{'package_id': 'windows-app', 'action': 'uninstall'}], 'extensions': [], 'updates': []},
        events=events,
        updates_view={'generated_at': 'now', 'items': [{'package_id': 'ripgrep', 'action': 'update'}]},
        packages_view={'generated_at': 'now', 'items': [{'package_id': 'hello', 'action': 'uninstall', 'state': 'undeclared'}]},
    )

    assert summary['cached_at'] == '2026-08-15T13:59:34+00:00'
    assert summary['packages']['items'] == [
        {'package_id': 'hello', 'state': 'undeclared', 'detected': {'source': 'manual', 'path': '/tmp/hello'}}
    ]
    assert summary['configure']['needs_run'] == [{'name': 'sym', 'needs_run': True}]
    assert [item['id'] for item in summary['extensions']['items']] == ['golang.go']
    assert summary['decisions']['packages'][0]['package_id'] == 'windows-app'
    assert summary['updates_view']['items'][0]['package_id'] == 'ripgrep'
    assert summary['packages_view']['items'][0]['package_id'] == 'hello'
    assert summary['last_run']['exit_code'] == 1
    assert summary['recent_errors'] == []
