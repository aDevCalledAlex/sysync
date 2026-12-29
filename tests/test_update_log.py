from __future__ import annotations

from pathlib import Path
import sys


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.update_log import UpdateLogWriter, default_update_log_path


def test_default_update_log_path_lives_under_local_state(tmp_path: Path) -> None:
    assert default_update_log_path(tmp_path) == tmp_path / '.local/update-log.jsonl'


def test_read_all_returns_empty_list_when_no_file_exists(tmp_path: Path) -> None:
    writer = UpdateLogWriter(path=tmp_path / 'update-log.jsonl')

    assert writer.read_all() == []


def test_append_then_read_all_round_trips_in_order(tmp_path: Path) -> None:
    writer = UpdateLogWriter(path=tmp_path / 'update-log.jsonl')

    writer.append({'package_id': 'ripgrep', 'from_version': '13.0.0', 'to_version': '14.0.0', 'outcome': 'success'})
    writer.append({'package_id': 'wezterm', 'from_version': '1.0', 'to_version': '2.0', 'outcome': 'failure'})

    assert writer.read_all() == [
        {'package_id': 'ripgrep', 'from_version': '13.0.0', 'to_version': '14.0.0', 'outcome': 'success'},
        {'package_id': 'wezterm', 'from_version': '1.0', 'to_version': '2.0', 'outcome': 'failure'},
    ]


def test_append_creates_parent_directory(tmp_path: Path) -> None:
    writer = UpdateLogWriter(path=tmp_path / 'nested/.local/update-log.jsonl')

    writer.append({'package_id': 'ripgrep'})

    assert writer.path.exists()
