from __future__ import annotations

from pathlib import Path

from sysync.status_cache import StatusCacheReader, StatusCacheWriter, default_status_cache_path


def test_default_status_cache_path(tmp_path: Path) -> None:
    assert default_status_cache_path(tmp_path) == tmp_path / '.local/status-cache.json'


def test_reader_returns_none_when_missing(tmp_path: Path) -> None:
    reader = StatusCacheReader(path=tmp_path / 'status-cache.json')

    assert reader.read() is None


def test_writer_reader_round_trip(tmp_path: Path) -> None:
    path = tmp_path / 'nested' / 'status-cache.json'
    payload = {'generated_at': '2026-07-14T00:00:00+00:00', 'domain_statuses': {'packages': {'has_drift': True}}}

    StatusCacheWriter(path=path).write(payload)

    assert StatusCacheReader(path=path).read() == payload


def test_writer_overwrites_previous_value(tmp_path: Path) -> None:
    path = tmp_path / 'status-cache.json'
    writer = StatusCacheWriter(path=path)

    writer.write({'generated_at': 'first', 'domain_statuses': {}})
    writer.write({'generated_at': 'second', 'domain_statuses': {'packages': {'has_drift': False}}})

    assert StatusCacheReader(path=path).read() == {
        'generated_at': 'second',
        'domain_statuses': {'packages': {'has_drift': False}},
    }
