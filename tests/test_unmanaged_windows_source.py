from __future__ import annotations

import subprocess

from sysync.sources.base import UnmanagedSource


class MappedRunner:
    def __init__(self, outputs: dict[tuple[str, ...], str]) -> None:
        self._outputs = outputs

    def run(self, command: list[str]):
        stdout = self._outputs.get(tuple(command), '')
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')


def _row(name: str, id_: str, version: str, available: str, source: str) -> str:
    return f'{name:<24}{id_:<30}{version:<13}{available:<13}{source}'


def test_supports_platform_now_includes_windows() -> None:
    source = UnmanagedSource()

    assert source.supports_platform('windows') is True
    assert source.supports_platform('mac') is True
    assert source.supports_platform('android-termux') is False


def test_discover_on_windows_only_reports_rows_winget_cannot_manage() -> None:
    header = _row('Name', 'Id', 'Version', 'Available', 'Source')
    separator = '-' * len(header)
    rows = [
        _row('Visual Studio Code', 'Microsoft.VisualStudioCode', '1.90.0', '', 'winget'),
        # Blank Source -- winget only knows this from Add/Remove Programs, can't manage it.
        _row('Some Vendor Tool', 'SomeVendorTool_1a2b3c', '4.2.0', '', ''),
    ]
    runner = MappedRunner(
        {('winget', 'list', '--accept-source-agreements', '--disable-interactivity'): '\n'.join([header, separator, *rows])}
    )
    source = UnmanagedSource()

    records = source.discover(runner, platform='windows')

    assert records == [{'id': 'some-vendor-tool', 'source': 'unmanaged', 'name': 'Some Vendor Tool', 'native_id': 'SomeVendorTool_1a2b3c'}]


def test_build_uninstall_action_returns_none_for_windows_records() -> None:
    source = UnmanagedSource()

    assert source.build_uninstall_action({'id': 'some-vendor-tool', 'source': 'unmanaged'}) is None


def test_discover_returns_empty_for_unsupported_platform() -> None:
    source = UnmanagedSource()

    assert source.discover(MappedRunner({}), platform='android-termux') == []
