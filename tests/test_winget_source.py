from __future__ import annotations

import subprocess

from sysync.package_model import PackageMetadata
from sysync.sources.winget import WingetSource, parse_winget_table


class MappedRunner:
    def __init__(self, outputs: dict[tuple[str, ...], str]) -> None:
        self._outputs = outputs

    def run(self, command: list[str]):
        stdout = self._outputs.get(tuple(command), '')
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr='')


def _row(name: str, id_: str, version: str, available: str, source: str) -> str:
    return f'{name:<24}{id_:<30}{version:<13}{available:<13}{source}'


def _sample_table() -> str:
    header = _row('Name', 'Id', 'Version', 'Available', 'Source')
    separator = '-' * len(header)
    rows = [
        _row('Discord', 'Discord.Discord', '1.0.9013', '', 'winget'),
        _row('Visual Studio Code', 'Microsoft.VisualStudioCode', '1.90.0', '1.91.0', 'winget'),
        # No matching source (an ARP-only entry winget can't manage) -- must be excluded.
        _row('Some Local Tool', 'SomeLocalTool', '2.0.0', '', ''),
    ]
    return '\n'.join([header, separator, *rows])


def test_parse_winget_table_slices_rows_by_header_offset() -> None:
    rows = parse_winget_table(_sample_table())

    assert rows == [
        {'Name': 'Discord', 'Id': 'Discord.Discord', 'Version': '1.0.9013', 'Available': '', 'Source': 'winget'},
        {
            'Name': 'Visual Studio Code',
            'Id': 'Microsoft.VisualStudioCode',
            'Version': '1.90.0',
            'Available': '1.91.0',
            'Source': 'winget',
        },
        {'Name': 'Some Local Tool', 'Id': 'SomeLocalTool', 'Version': '2.0.0', 'Available': '', 'Source': ''},
    ]


def test_parse_winget_table_returns_empty_for_unrecognized_output() -> None:
    assert parse_winget_table('No installed package found matching input criteria.') == []


def test_supports_platform_is_windows_only() -> None:
    source = WingetSource()

    assert source.supports_platform('windows') is True
    assert source.supports_platform('mac') is False


def test_discover_only_returns_records_winget_itself_can_manage() -> None:
    source = WingetSource()
    runner = MappedRunner(
        {('winget', 'list', '--accept-source-agreements', '--disable-interactivity'): _sample_table()}
    )

    records = source.discover(runner, platform='windows')

    assert records == [
        {'id': 'discord-discord', 'source': 'winget', 'winget_id': 'Discord.Discord'},
        {'id': 'microsoft-visualstudiocode', 'source': 'winget', 'winget_id': 'Microsoft.VisualStudioCode'},
    ]


def test_load_desired_preserves_declared_id_case() -> None:
    source = WingetSource()

    desired = source.load_desired('Microsoft.VisualStudioCode', None, platform='windows')

    assert desired.id == 'Microsoft.VisualStudioCode'
    assert desired.normalized_id == 'microsoft-visualstudiocode'
    assert desired.source == 'winget'


def test_load_desired_picks_up_aliases_from_metadata() -> None:
    source = WingetSource()
    meta = PackageMetadata(package_id='Microsoft.VisualStudioCode', name='VS Code')

    desired = source.load_desired('Microsoft.VisualStudioCode', meta, platform='windows')

    assert 'vs-code' in desired.aliases


def test_build_install_action_uses_the_exact_winget_id() -> None:
    source = WingetSource()
    desired = source.load_desired('Microsoft.VisualStudioCode', None, platform='windows')

    action = source.build_install_action(desired)

    assert action is not None
    assert action.kind == 'install'
    assert action.source == 'winget'
    assert action.package_id == 'Microsoft.VisualStudioCode'


def test_build_uninstall_action_uses_the_discovered_winget_id() -> None:
    source = WingetSource()
    record = {'id': 'microsoft-visualstudiocode', 'source': 'winget', 'winget_id': 'Microsoft.VisualStudioCode'}

    action = source.build_uninstall_action(record)

    assert action is not None
    assert action.kind == 'uninstall'
    assert action.package_id == 'Microsoft.VisualStudioCode'


def test_build_uninstall_action_ignores_records_from_other_sources() -> None:
    source = WingetSource()

    assert source.build_uninstall_action({'id': 'discord', 'source': 'brew'}) is None
