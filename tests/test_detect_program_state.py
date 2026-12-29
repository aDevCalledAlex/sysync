from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest
import yaml


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.package_state import (
    CommandRunner,
    PackageStateReconciler,
    build_report,
    collect_brew_casks,
    collect_brew_formulas,
    collect_mas,
    collect_npm,
    collect_pipx,
    collect_unmanaged_cli,
    collect_unmanaged_gui_mac,
    format_report_json,
    format_report_plain,
    load_machine_manifest,
    load_package_metadata,
)


class FakeRunner(CommandRunner):
    def __init__(self, outputs: dict[tuple[str, ...], str]):
        self.outputs = outputs

    def run(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        key = tuple(command)
        if key not in self.outputs:
            raise AssertionError(f'unexpected command: {command}')
        return subprocess.CompletedProcess(command, 0, stdout=self.outputs[key], stderr='')


@pytest.fixture
def manifest_files(tmp_path: Path) -> tuple[Path, Path]:
    machine_path = tmp_path / 'machine.yaml'
    metadata_path = tmp_path / 'package_metadata.yaml'

    machine_path.write_text(
        textwrap.dedent(
            '''
            brew:
              - ripgrep
              - ffmpeg
            cask:
              - google-chrome
              - karabiner-elements
              - zoom
            pipx:
              - beets
            npm:
              - ticktick-cli
            mas:
              - audible
            script:
              - claude
            url:
              - minidsp-device-console
            rippling:
              - slack
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    metadata_path.write_text(
        textwrap.dedent(
            '''
            audible:
              name: 'Audible: Audiobooks & Podcasts'
              app_id: 379693831
            zoom:
              discovery_names:
                - zoom.us
            google-chrome:
              aliases:
                - google chrome
            karabiner-eventviewer:
              managed_by: karabiner-elements
            safari:
              ignore_on:
                - mac
            minidsp-device-console:
              - url: https://example.com/minidsp
                platforms: [mac]
            claude:
              script:
                - shell: bash
                  cmd: curl -fsSL https://claude.ai/install.sh | bash
                  platforms: [mac, linux]
                - shell: powershell
                  cmd: irm https://claude.ai/install.ps1 | iex
                  platforms: [windows]
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    return machine_path, metadata_path


def test_loaders_expand_source_grouped_manifest_and_sparse_metadata(manifest_files: tuple[Path, Path]) -> None:
    machine_path, metadata_path = manifest_files

    metadata = load_package_metadata(metadata_path)
    desired = load_machine_manifest(machine_path, metadata)

    assert desired['ripgrep'].source == 'brew'
    assert desired['ripgrep'].channel == 'formula'
    assert desired['google-chrome'].source == 'brew'
    assert desired['google-chrome'].channel == 'cask'
    assert desired['audible'].app_id == 379693831
    assert 'zoom-us' in desired['zoom'].aliases
    assert desired['claude'].source == 'script'
    assert desired['claude'].install_script_shell == 'bash'
    assert desired['claude'].install_script_cmd == 'curl -fsSL https://claude.ai/install.sh | bash'
    assert desired['ticktick-cli'].source == 'npm'
    assert desired['minidsp-device-console'].source == 'url'
    assert metadata['karabiner-eventviewer'].managed_by == 'karabiner-elements'
    assert metadata['safari'].ignore_on == ('mac',)


def test_load_machine_manifest_resolves_platform_specific_url_metadata(tmp_path: Path) -> None:
    machine_path = tmp_path / 'machine.yaml'
    metadata_path = tmp_path / 'package_metadata.yaml'
    machine_path.write_text('url:\n  - minidsp-device-console\n', encoding='utf-8')
    metadata_path.write_text(
        textwrap.dedent(
            '''
            minidsp-device-console:
              url:
                mac: https://example.com/minidsp.dmg
                windows: https://example.com/minidsp.exe
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    metadata = load_package_metadata(metadata_path)

    mac = load_machine_manifest(machine_path, metadata, platform='mac')
    windows = load_machine_manifest(machine_path, metadata, platform='windows')
    android = load_machine_manifest(machine_path, metadata, platform='android-termux')

    assert mac['minidsp-device-console'].install_url == 'https://example.com/minidsp.dmg'
    assert windows['minidsp-device-console'].install_url == 'https://example.com/minidsp.exe'
    assert android['minidsp-device-console'].install_url is None


def test_load_machine_manifest_supports_top_level_url_list_metadata(tmp_path: Path) -> None:
    machine_path = tmp_path / 'machine.yaml'
    metadata_path = tmp_path / 'package_metadata.yaml'
    machine_path.write_text('url:\n  - minidsp-device-console\n', encoding='utf-8')
    metadata_path.write_text(
        textwrap.dedent(
            '''
            minidsp-device-console:
              - url: https://example.com/minidsp.dmg
                platforms: [mac]
              - url: https://example.com/minidsp.exe
                platforms: [windows]
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    metadata = load_package_metadata(metadata_path)

    mac = load_machine_manifest(machine_path, metadata, platform='mac')
    windows = load_machine_manifest(machine_path, metadata, platform='windows')
    android = load_machine_manifest(machine_path, metadata, platform='android-termux')

    assert mac['minidsp-device-console'].install_url == 'https://example.com/minidsp.dmg'
    assert windows['minidsp-device-console'].install_url == 'https://example.com/minidsp.exe'
    assert android['minidsp-device-console'].install_url is None


def test_load_machine_manifest_rejects_legacy_flat_schema(tmp_path: Path) -> None:
    machine_path = tmp_path / 'machine.yaml'
    machine_path.write_text('ripgrep: brew\n', encoding='utf-8')

    with pytest.raises(ValueError, match='must be a list'):
        load_machine_manifest(machine_path, {})


def test_build_report_applies_metadata_before_undeclared_classification(
    manifest_files: tuple[Path, Path],
) -> None:
    machine_path, metadata_path = manifest_files
    metadata = load_package_metadata(metadata_path)
    desired = load_machine_manifest(machine_path, metadata)
    discovered = [
        {'id': 'ripgrep', 'source': 'brew', 'channel': 'formula', 'explicit': True},
        {'id': 'ffmpeg', 'source': 'brew', 'channel': 'formula', 'explicit': False},
        {'id': 'google-chrome', 'source': 'brew', 'channel': 'cask'},
        {'id': 'google-chrome', 'source': 'unmanaged', 'kind': 'gui'},
        {'id': 'karabiner-elements', 'source': 'brew', 'channel': 'cask'},
        {'id': 'karabiner-eventviewer', 'source': 'unmanaged', 'kind': 'gui'},
        {'id': 'audible-audiobooks-podcasts', 'source': 'mas', 'app_id': 379693831},
        {'id': 'zoom-us', 'source': 'unmanaged', 'kind': 'gui'},
        {'id': 'minidsp-device-console', 'source': 'unmanaged', 'kind': 'gui'},
        {'id': 'safari', 'source': 'unmanaged', 'kind': 'gui'},
        {'id': 'vlc', 'source': 'unmanaged', 'kind': 'gui'},
        {'id': 'fd', 'source': 'brew', 'channel': 'formula', 'explicit': True},
    ]

    report = build_report(desired, discovered, metadata=metadata, platform='mac')
    items = {item['id']: item for item in report['items']}

    assert items['ffmpeg']['state'] == 'correct'
    assert items['ffmpeg']['install_reason'] == 'dependency'
    assert items['google-chrome']['state'] == 'correct'
    assert items['google-chrome']['matched_sources'] == ['brew']
    assert items['karabiner-elements']['state'] == 'correct'
    assert items['ripgrep']['doc_url'] == 'https://formulae.brew.sh/formula/ripgrep'
    assert items['ripgrep']['reason'] is None
    assert 'karabiner-eventviewer' not in items
    assert items['audible']['state'] == 'correct'
    assert items['zoom']['state'] == 'wrong_source'
    assert items['minidsp-device-console']['state'] == 'correct'
    assert items['slack']['state'] == 'skipped'
    assert items['fd']['state'] == 'undeclared'
    assert items['vlc']['state'] == 'undeclared'
    assert 'safari' not in items
    assert report['summary'] == {
        'correct': 6,
        'missing': 3,
        'wrong_source': 1,
        'multi_source': 0,
        'undeclared': 2,
        'skipped': 1,
    }


def test_build_report_prefers_explicit_metadata_reason_and_doc_url(tmp_path: Path) -> None:
    machine_path = tmp_path / 'machine.yaml'
    metadata_path = tmp_path / 'package_metadata.yaml'
    machine_path.write_text('brew:\n  - ripgrep\n', encoding='utf-8')
    metadata_path.write_text(
        textwrap.dedent(
            '''
            ripgrep:
              name: ripgrep
              reason: A fast line-oriented search tool.
              doc_url: https://github.com/BurntSushi/ripgrep
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    metadata = load_package_metadata(metadata_path)
    desired = load_machine_manifest(machine_path, metadata)
    discovered = [{'id': 'ripgrep', 'source': 'brew', 'channel': 'formula', 'explicit': True}]

    report = build_report(desired, discovered, metadata=metadata, platform='mac')
    item = next(i for i in report['items'] if i['id'] == 'ripgrep')

    assert item['reason'] == 'A fast line-oriented search tool.'
    assert item['display_name'] == 'ripgrep'
    assert item['doc_url'] == 'https://github.com/BurntSushi/ripgrep'


def test_build_report_does_not_apply_metadata_from_another_profile(tmp_path: Path) -> None:
    machine_path = tmp_path / 'programs.yaml'
    metadata_path = tmp_path / 'package_metadata.yaml'
    machine_path.write_text('cask:\n  - cursor\n', encoding='utf-8')
    metadata_path.write_text(
        textwrap.dedent(
            '''
            Anysphere.Cursor:
              name: Cursor
              reason: Windows package
            cursor:
              name: Cursor
              reason: Mac package
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    metadata = load_package_metadata(metadata_path)
    desired = load_machine_manifest(machine_path, metadata, platform='mac')
    discovered = [{'id': 'cursor', 'source': 'brew', 'channel': 'cask'}]

    report = build_report(desired, discovered, metadata=metadata, platform='mac')

    assert report['items'] == [
        {
            'id': 'cursor',
            'desired_source': 'brew',
            'desired_channel': 'cask',
            'matched_sources': ['brew'],
            'state': 'correct',
            'display_name': 'Cursor',
            'description': None,
            'reason': 'Mac package',
            'doc_url': 'https://formulae.brew.sh/cask/cursor',
            'changelog_url': None,
        }
    ]


def test_load_package_metadata_parses_requires_manual_update(tmp_path: Path) -> None:
    metadata_path = tmp_path / 'package_metadata.yaml'
    metadata_path.write_text(
        textwrap.dedent(
            '''
            displaylink:
              requires_manual_update: true
            ripgrep:
              description: A fast line-oriented search tool.
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    metadata = load_package_metadata(metadata_path)

    assert metadata['displaylink'].requires_manual_update is True
    assert metadata['ripgrep'].requires_manual_update is False
    assert metadata['ripgrep'].description == 'A fast line-oriented search tool.'
    assert metadata['ripgrep'].reason is None


def test_repository_package_catalog_has_identity_description_reason_and_links() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    setup_root = repo_root / 'config/setup'
    metadata = load_package_metadata(setup_root / 'package_metadata.yaml')
    declared_ids: set[str] = set()
    for manifest_path in (setup_root / 'config').glob('*/programs.yaml'):
        raw = yaml.safe_load(manifest_path.read_text(encoding='utf-8')) or {}
        declared_ids.update(package_id for package_ids in raw.values() for package_id in (package_ids or ()))

    assert declared_ids <= metadata.keys()
    assert all(meta.name for meta in metadata.values())
    assert all(meta.description for meta in metadata.values())
    assert all(meta.reason for meta in metadata.values())
    # Native imported inventory can have genuinely unavailable vendor links. Preserve
    # verifiable package provenance instead of manufacturing documentation/changelogs.
    assert all(meta.doc_url or meta.windows_inventory for meta in metadata.values())
    assert all(meta.changelog_url or meta.windows_inventory for meta in metadata.values())
    assert all(
        all(meta.windows_inventory.get(key) for key in ('native_id', 'observed_name', 'source', 'observed_at'))
        for meta in metadata.values() if meta.windows_inventory
    )
    assert not any(
        'formulae.brew.sh' in meta.changelog_url or 'winget.run' in meta.changelog_url
        for meta in metadata.values() if meta.changelog_url
    )


def test_mas_declared_package_installed_manually_is_wrong_source_not_split(
    manifest_files: tuple[Path, Path],
) -> None:
    machine_path, metadata_path = manifest_files
    metadata = load_package_metadata(metadata_path)
    desired = load_machine_manifest(machine_path, metadata)
    discovered = [
        {'id': 'audible-audiobooks-podcasts', 'source': 'unmanaged', 'kind': 'gui', 'path': '/Applications/Audible.app'},
    ]

    report = build_report(desired, discovered, metadata=metadata, platform='mac')
    items = {item['id']: item for item in report['items']}

    assert items['audible']['state'] == 'wrong_source'
    assert items['audible']['matched_sources'] == ['unmanaged']


def test_brew_formula_collection_distinguishes_installed_from_explicit() -> None:
    runner = FakeRunner(
        {
            ('brew', 'list', '--formula'): 'ripgrep\nffmpeg\n',
            ('brew', 'leaves'): 'ripgrep\n',
        }
    )

    records = collect_brew_formulas(runner)

    assert records == [
        {'id': 'ripgrep', 'source': 'brew', 'channel': 'formula', 'explicit': True},
        {'id': 'ffmpeg', 'source': 'brew', 'channel': 'formula', 'explicit': False},
    ]


def test_other_collectors_remain_thin_boundaries() -> None:
    assert collect_brew_casks(FakeRunner({('brew', 'list', '--cask'): 'wezterm\n'})) == [
        {'id': 'wezterm', 'source': 'brew', 'channel': 'cask'}
    ]
    assert collect_pipx(FakeRunner({('pipx', 'list', '--json'): json.dumps({'venvs': {'beets': {}}})})) == [
        {'id': 'beets', 'source': 'pipx'}
    ]
    assert collect_npm(
        FakeRunner(
            {
                ('npm', 'list', '-g', '--depth=0', '--json'): json.dumps(
                    {'dependencies': {'corepack': {}, 'npm': {}, 'ticktick-cli': {}}}
                )
            }
        )
    ) == [{'id': 'ticktick-cli', 'source': 'npm', 'package_name': 'ticktick-cli'}]
    assert collect_mas(
        FakeRunner({('mas', 'list'): '379693831 Audible: Audiobooks & Podcasts (5.99.1)\n'})
    ) == [{'id': 'audible-audiobooks-podcasts', 'source': 'mas', 'app_id': 379693831}]


@pytest.mark.skipif(sys.platform == 'win32', reason='Requires POSIX executable permission bits')
def test_unmanaged_collectors_only_report_non_managed_entries(tmp_path: Path) -> None:
    applications = tmp_path / 'Applications'
    user_bin = tmp_path / 'bin'
    brew_root = tmp_path / 'brew'
    applications.mkdir()
    user_bin.mkdir()
    brew_root.mkdir()
    (applications / 'Safari.app').mkdir()
    (applications / 'VLC.app').mkdir()
    (user_bin / 'my-tool').write_text('#!/bin/sh\n', encoding='utf-8')
    (user_bin / 'my-tool').chmod(0o755)
    (user_bin / 'sysync').write_text(
        '#!/usr/bin/env bash\n# solorepo-user-bin: managed-by=config/bin/install.py name=sysync\n',
        encoding='utf-8',
    )
    (user_bin / 'sysync').chmod(0o755)
    (user_bin / 'brew-tool').symlink_to(brew_root / 'tool')

    gui = collect_unmanaged_gui_mac([applications])
    cli = collect_unmanaged_cli([user_bin], managed_prefixes=[brew_root])

    assert gui == [
        {'id': 'safari', 'source': 'unmanaged', 'kind': 'gui', 'path': str(applications / 'Safari.app')},
        {'id': 'vlc', 'source': 'unmanaged', 'kind': 'gui', 'path': str(applications / 'VLC.app')},
    ]
    assert cli == [{'id': 'my-tool', 'source': 'unmanaged', 'kind': 'cli', 'path': str(user_bin / 'my-tool')}]


def test_output_formatters_keep_json_compact_and_plain_text_explicit_about_missing_rich(
    manifest_files: tuple[Path, Path],
) -> None:
    machine_path, metadata_path = manifest_files
    metadata = load_package_metadata(metadata_path)
    report = build_report(load_machine_manifest(machine_path, metadata), [], metadata=metadata, platform='mac')

    compact = format_report_json(report)
    plain = format_report_plain(report, rich_available=False)

    assert '\n' not in compact
    assert json.loads(compact)['summary']['missing'] == 10
    assert 'rich is not available' in plain


def test_package_state_reconciler_reports_drift_from_injected_runner(
    manifest_files: tuple[Path, Path],
) -> None:
    machine_path, metadata_path = manifest_files
    runner = FakeRunner(
        {
            ('brew', 'list', '--formula'): 'ripgrep\n',
            ('brew', 'leaves'): 'ripgrep\n',
            ('brew', 'list', '--cask'): '',
            ('pipx', 'list', '--json'): json.dumps({'venvs': {}}),
            ('npm', 'list', '-g', '--depth=0', '--json'): json.dumps({'dependencies': {}}),
            ('mas', 'list'): '',
        }
    )

    reconciler = PackageStateReconciler(
        machine_manifest_path=machine_path,
        metadata_path=metadata_path,
        runner=runner,
    )

    status = reconciler.status()
    items = {item['id']: item for item in status['report']['items']}

    assert status['has_drift'] is True
    assert items['ripgrep']['state'] == 'correct'
    assert items['ffmpeg']['state'] == 'missing'
    assert items['slack']['state'] == 'skipped'
