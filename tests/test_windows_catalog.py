from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from sysync.package_reconciler import build_sync_actions, build_update_actions, build_available_update_candidates, build_inventory_candidates
from sysync.package_state import build_report, load_machine_manifest, load_package_metadata
from sysync.package_model import PackageMetadata
from sysync.sources.base import UnmanagedSource, windows_inventory_identity


@pytest.mark.parametrize('platform', ['mac', 'windows'])
@pytest.mark.parametrize('installed', [False, True])
def test_chrome_declarations_are_ignored_without_actions(tmp_path, platform, installed):
    manifest = tmp_path / 'programs.yaml'
    manifest.write_text('chrome: [messages]\n')
    desired = load_machine_manifest(manifest, {}, platform=platform)
    records = [{'id': 'messages', 'source': 'unmanaged'}] if installed else []
    report = build_report(desired, records, metadata={}, platform=platform)
    snapshot = {'desired_packages': desired, 'discovered_records': records, 'report': report}
    assert report['items'] == []
    assert not any(report['summary'].values())
    assert build_inventory_candidates(snapshot) == []
    assert build_sync_actions(snapshot, machine_resolution_package_ids={'messages'}) == []
    assert build_update_actions(snapshot) == []
    assert build_available_update_candidates(snapshot, {}) == []


@pytest.mark.parametrize('source', ['msstore', 'msix', 'steam', 'battlenet', 'ea', 'chocolatey', 'msys2', 'manual'])
def test_unsupported_windows_origins_remain_visible_without_lifecycle_actions(tmp_path, source):
    manifest = tmp_path / 'programs.yaml'
    manifest.write_text(yaml.safe_dump({source: ['app']}))
    desired = load_machine_manifest(manifest, {}, platform='windows')
    records = [{'id': 'app', 'source': 'unmanaged' if source == 'manual' else source}]
    report = build_report(desired, records, metadata={}, platform='windows')
    snapshot = {'desired_packages': desired, 'discovered_records': records, 'report': report}

    assert report['items'][0]['state'] == 'skipped'
    assert report['items'][0]['skip_reason']
    assert build_sync_actions(snapshot, machine_resolution_package_ids={'app'}) == []
    assert build_update_actions(snapshot) == []
    assert build_available_update_candidates(snapshot, {}) == []
    candidate = build_inventory_candidates(snapshot)[0]
    assert candidate.to_dict()['skip_reason']
    assert candidate.supports_uninstall is False
    assert candidate.supports_machine_resolution is False


def test_inventory_only_blocks_even_supported_adapter_and_explicit_removal(tmp_path):
    manifest = tmp_path / 'programs.yaml'
    metadata_file = tmp_path / 'metadata.yaml'
    manifest.write_text('winget: [Microsoft.VCRedist]\n')
    metadata_file.write_text('Microsoft.VCRedist:\n  inventory_only_on: [windows]\n')
    metadata = load_package_metadata(metadata_file)
    desired = load_machine_manifest(manifest, metadata, platform='windows')
    records = [{'id': 'microsoft-vcredist', 'source': 'winget', 'winget_id': 'Microsoft.VCRedist'}]
    report = build_report(desired, records, metadata=metadata, platform='windows')
    snapshot = {'desired_packages': desired, 'discovered_records': records, 'report': report}

    assert report['items'][0]['state'] == 'skipped'
    assert build_sync_actions(snapshot, machine_resolution_package_ids={'Microsoft.VCRedist'}) == []
    assert build_update_actions(snapshot) == []
    assert build_available_update_candidates(snapshot, {('winget', None, 'microsoft-vcredist'): ('1', '2')}) == []
    assert not build_inventory_candidates(snapshot)[0].supports_uninstall
    assert load_machine_manifest(manifest, metadata, platform='mac')['Microsoft.VCRedist'].skip_reason is None


@pytest.mark.parametrize(('native_id', 'source', 'expected'), [
    ('XP123', 'msstore', ('msstore', 'xp123')),
    ('MSIX\\Vendor.App_1.2.3.4_x64__publisher', '', ('msix', 'vendor-app')),
    ('MSIX\\Vendor.App_2.0.0.0_arm64__publisher', '', ('msix', 'vendor-app')),
    ('ARP\\Machine\\X64\\Steam App 123', '', ('steam', 'steam-123')),
    ('ARP\\Machine\\X64\\{guid}', '', ('unmanaged', 'vendor-app')),
])
def test_windows_identity_preserves_known_origin_and_stable_package_identity(native_id, source, expected):
    assert windows_inventory_identity(native_id, 'Vendor App', source) == expected


def test_windows_inventory_retains_store_rows_instead_of_dropping_them():
    header = f'{"Name":<24}{"Id":<40}{"Version":<14}Source'
    row = f'{"Example":<24}{"XP123":<40}{"1.0":<14}msstore'

    class Runner:
        def run(self, command):
            return subprocess.CompletedProcess(command, 0, stdout='\n'.join([header, '-' * len(header), row]))

    records = UnmanagedSource().discover(Runner(), platform='windows')
    assert records == [{'id': 'xp123', 'source': 'msstore', 'name': 'Example', 'native_id': 'XP123'}]


def test_unknown_source_typo_still_fails_validation(tmp_path):
    manifest = tmp_path / 'programs.yaml'
    manifest.write_text('wingte: [app]\n')
    with pytest.raises(ValueError, match='Unsupported package source'):
        load_machine_manifest(manifest, {}, platform='windows')


@pytest.mark.parametrize('source', ['url', 'pipx', 'brew', 'cask', 'mas', 'ios'])
def test_adapter_unavailable_on_windows_is_skipped_before_install(tmp_path, source):
    manifest = tmp_path / 'programs.yaml'
    manifest.write_text(yaml.safe_dump({source: ['app']}))
    desired = load_machine_manifest(manifest, {}, platform='windows')
    report = build_report(desired, [], metadata={}, platform='windows')
    assert report['items'][0]['state'] == 'skipped'
    assert 'Windows' in report['items'][0]['skip_reason']
    assert build_sync_actions({'desired_packages': desired, 'discovered_records': [], 'report': report}) == []


def test_verified_launcher_origin_requires_exact_native_identity(tmp_path):
    manifest = tmp_path / 'programs.yaml'
    manifest.write_text('battlenet: [game]\n')
    metadata = {'game': PackageMetadata(package_id='game', name='Game', windows_inventory={
        'native_id': 'ARP\\Machine\\X86\\Game', 'source': 'battlenet',
    })}
    desired = load_machine_manifest(manifest, metadata, platform='windows')
    record = {'id': 'game', 'source': 'unmanaged', 'native_id': 'ARP\\Machine\\X86\\Game'}
    assert build_report(desired, [record], metadata=metadata, platform='windows')['items'][0]['matched_sources'] == ['battlenet']
    record['native_id'] = 'different-registration'
    assert build_report(desired, [record], metadata=metadata, platform='windows')['items'][0]['matched_sources'] == ['unmanaged']


def test_supported_native_id_keeps_uninstall_capability_after_normalization(tmp_path):
    manifest = tmp_path / 'programs.yaml'
    manifest.write_text('winget: [Vendor.App]\n')
    desired = load_machine_manifest(manifest, {}, platform='windows')
    records = [{'id': 'vendor-app', 'source': 'winget', 'winget_id': 'Vendor.App'}]
    report = build_report(desired, records, metadata={}, platform='windows')
    candidate = build_inventory_candidates({'desired_packages': desired, 'discovered_records': records, 'report': report})[0]
    assert candidate.detected.source == 'winget'
    assert candidate.supports_uninstall


def test_repository_windows_catalog_has_unique_identities_and_truthful_metadata():
    root = Path(__file__).resolve().parents[3] / 'config/setup'
    metadata = load_package_metadata(root / 'package_metadata.yaml')
    manifest = root / 'config/windows/programs.yaml'
    groups = yaml.safe_load(manifest.read_text(encoding='utf-8'))
    ids = [package_id for packages in groups.values() for package_id in packages]
    assert len(ids) == len(set(ids))
    assert set(ids) <= metadata.keys()
    desired = load_machine_manifest(manifest, metadata, platform='windows')
    for package_id in ids:
        meta = metadata[package_id]
        assert meta.name and meta.description and meta.reason
        assert meta.doc_url or meta.windows_inventory
        assert meta.changelog_url or meta.windows_inventory
        if 'windows' in meta.inventory_only_on:
            assert desired[package_id].skip_reason == 'inventory only on this platform'

