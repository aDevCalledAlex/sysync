from __future__ import annotations

from pathlib import Path
import subprocess

from sysync.package_model import PackageMetadata
from sysync.sources.ios import IosSource


class MappedRunner:
    def __init__(self, outputs: dict[tuple[str, ...], str]) -> None:
        self._outputs = outputs

    def run(self, command: list[str]):
        stdout = self._outputs.get(tuple(command), '')
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')


def _make_wrapped_app(root: Path, name: str) -> Path:
    wrapper_app = root / f'{name}.app' / 'Wrapper' / f'{name}.app'
    wrapper_app.mkdir(parents=True)
    (wrapper_app / 'Info.plist').touch()
    return wrapper_app / 'Info.plist'


def test_discover_finds_wrapped_ios_apps_and_reads_installed_version(tmp_path: Path) -> None:
    plist_path = _make_wrapped_app(tmp_path, 'Audible')
    (tmp_path / 'PlainApp.app').mkdir()  # no Wrapper -- ordinary Mac app, should be ignored

    runner = MappedRunner(
        {('/usr/libexec/PlistBuddy', '-c', 'Print :CFBundleShortVersionString', str(plist_path)): '4.72.2\n'}
    )
    source = IosSource(app_roots=(tmp_path,))

    records = source.discover(runner, platform='mac')

    assert records == [{'id': 'audible', 'source': 'ios', 'installed_version': '4.72.2'}]


def test_discover_skips_app_when_plist_read_fails(tmp_path: Path) -> None:
    _make_wrapped_app(tmp_path, 'Audible')

    class FailingRunner:
        def run(self, command: list[str]):
            raise subprocess.CalledProcessError(1, command)

    source = IosSource(app_roots=(tmp_path,))

    assert source.discover(FailingRunner(), platform='mac') == []


def test_discover_returns_empty_for_missing_root(tmp_path: Path) -> None:
    source = IosSource(app_roots=(tmp_path / 'does-not-exist',))

    assert source.discover(MappedRunner({}), platform='mac') == []


def test_load_desired_reuses_app_id_metadata() -> None:
    source = IosSource()
    meta = PackageMetadata(package_id='audible', app_id=379693831)

    desired = source.load_desired('audible', meta, platform='mac')

    assert desired.source == 'ios'
    assert desired.app_id == 379693831
    assert desired.normalized_id == 'audible'
