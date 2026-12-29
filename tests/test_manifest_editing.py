from __future__ import annotations

from pathlib import Path
import sys
import textwrap

import yaml


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.manifest_editing import MachineManifestEditor, PackageDescriptor, UndeclaredCandidate


def test_machine_manifest_editor_adds_candidate_to_correct_source_list(tmp_path: Path) -> None:
    machine_manifest = tmp_path / 'programs.yaml'
    metadata = tmp_path / 'package_metadata.yaml'
    machine_manifest.write_text(
        textwrap.dedent(
            '''
            manual: []
            cask:
              - wezterm
            brew:
              - bat
            mas: []
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )
    metadata.write_text('{}\n', encoding='utf-8')

    editor = MachineManifestEditor(machine_manifest_path=machine_manifest, metadata_path=metadata)
    editor.add_candidate(
        UndeclaredCandidate(
            package_id='tor-browser',
            state='undeclared',
            manifest=PackageDescriptor(source=None),
            detected=PackageDescriptor(source='brew', channel='cask'),
            target=PackageDescriptor(source='brew', channel='cask'),
        )
    )

    manifest = yaml.safe_load(machine_manifest.read_text(encoding='utf-8'))
    assert manifest['cask'] == ['tor-browser', 'wezterm']


def test_machine_manifest_editor_adds_manual_candidate_without_metadata(tmp_path: Path) -> None:
    machine_manifest = tmp_path / 'programs.yaml'
    metadata = tmp_path / 'package_metadata.yaml'
    machine_manifest.write_text('manual: []\n', encoding='utf-8')
    metadata.write_text('{}\n', encoding='utf-8')

    editor = MachineManifestEditor(machine_manifest_path=machine_manifest, metadata_path=metadata)
    editor.add_candidate(
        UndeclaredCandidate(
            package_id='cooklist',
            state='undeclared',
            manifest=PackageDescriptor(source=None),
            detected=PackageDescriptor(source='manual'),
            target=PackageDescriptor(source='manual'),
        )
    )

    manifest = yaml.safe_load(machine_manifest.read_text(encoding='utf-8'))
    assert manifest['manual'] == ['cooklist']
    assert yaml.safe_load(metadata.read_text(encoding='utf-8')) == {}


def test_machine_manifest_editor_adds_mas_metadata_when_needed(tmp_path: Path) -> None:
    machine_manifest = tmp_path / 'programs.yaml'
    metadata = tmp_path / 'package_metadata.yaml'
    machine_manifest.write_text('mas: []\n', encoding='utf-8')
    metadata.write_text('{}\n', encoding='utf-8')

    editor = MachineManifestEditor(machine_manifest_path=machine_manifest, metadata_path=metadata)
    editor.add_candidate(
        UndeclaredCandidate(
            package_id='audible',
            state='undeclared',
            manifest=PackageDescriptor(source=None),
            detected=PackageDescriptor(source='mas', app_id=379693831),
            target=PackageDescriptor(source='mas', app_id=379693831, display_name='Audible: Audiobooks & Podcasts'),
            display_name='Audible: Audiobooks & Podcasts',
        )
    )

    manifest = yaml.safe_load(machine_manifest.read_text(encoding='utf-8'))
    metadata_data = yaml.safe_load(metadata.read_text(encoding='utf-8'))
    assert manifest['mas'] == ['audible']
    assert metadata_data['audible']['app_id'] == 379693831
    assert metadata_data['audible']['name'] == 'Audible: Audiobooks & Podcasts'


def test_machine_manifest_editor_moves_candidate_between_sources(tmp_path: Path) -> None:
    machine_manifest = tmp_path / 'programs.yaml'
    metadata = tmp_path / 'package_metadata.yaml'
    machine_manifest.write_text(
        textwrap.dedent(
            '''
            manual: []
            brew:
              - beets
            pipx: []
            npm: []
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )
    metadata.write_text('{}\n', encoding='utf-8')

    editor = MachineManifestEditor(machine_manifest_path=machine_manifest, metadata_path=metadata)
    editor.move_candidate(
        UndeclaredCandidate(
            package_id='beets',
            state='wrong_source',
            manifest=PackageDescriptor(source='brew'),
            detected=PackageDescriptor(source='pipx'),
            target=PackageDescriptor(source='pipx'),
        )
    )

    manifest = yaml.safe_load(machine_manifest.read_text(encoding='utf-8'))
    assert manifest['brew'] == []
    assert manifest['pipx'] == ['beets']


def test_machine_manifest_editor_places_npm_after_pipx(tmp_path: Path) -> None:
    machine_manifest = tmp_path / 'programs.yaml'
    metadata = tmp_path / 'package_metadata.yaml'
    machine_manifest.write_text('pipx: []\nmas: []\n', encoding='utf-8')
    metadata.write_text('{}\n', encoding='utf-8')

    editor = MachineManifestEditor(machine_manifest_path=machine_manifest, metadata_path=metadata)
    editor.add_candidate(
        UndeclaredCandidate(
            package_id='ticktick-cli',
            state='undeclared',
            manifest=PackageDescriptor(source=None),
            detected=PackageDescriptor(source='npm'),
            target=PackageDescriptor(source='npm'),
        )
    )

    assert machine_manifest.read_text(encoding='utf-8') == 'pipx: []\nnpm:\n- ticktick-cli\nmas: []\n'


def test_machine_manifest_editor_removes_candidate_from_manifest(tmp_path: Path) -> None:
    machine_manifest = tmp_path / 'programs.yaml'
    metadata = tmp_path / 'package_metadata.yaml'
    machine_manifest.write_text('mas:\n  - audible\nmanual: []\n', encoding='utf-8')
    metadata.write_text('{}\n', encoding='utf-8')

    editor = MachineManifestEditor(machine_manifest_path=machine_manifest, metadata_path=metadata)
    editor.remove_candidate(
        UndeclaredCandidate(
            package_id='audible',
            state='wrong_source',
            manifest=PackageDescriptor(source='mas'),
            detected=PackageDescriptor(source='manual'),
            target=PackageDescriptor(source='manual'),
        )
    )

    manifest = yaml.safe_load(machine_manifest.read_text(encoding='utf-8'))
    assert manifest['mas'] == []


def test_machine_manifest_editor_sets_owner_in_metadata(tmp_path: Path) -> None:
    machine_manifest = tmp_path / 'programs.yaml'
    metadata = tmp_path / 'package_metadata.yaml'
    machine_manifest.write_text('manual: []\n', encoding='utf-8')
    metadata.write_text('karabiner-eventviewer:\n  discovery_names:\n    - Karabiner-EventViewer\n', encoding='utf-8')

    editor = MachineManifestEditor(machine_manifest_path=machine_manifest, metadata_path=metadata)
    editor.set_owner('karabiner-eventviewer', 'karabiner-elements')

    metadata_data = yaml.safe_load(metadata.read_text(encoding='utf-8'))
    assert metadata_data['karabiner-eventviewer']['managed_by'] == 'karabiner-elements'
    assert metadata_data['karabiner-eventviewer']['discovery_names'] == ['Karabiner-EventViewer']


def test_machine_manifest_editor_undeclare_removes_cask_not_brew_list(tmp_path: Path) -> None:
    """Casks are desired as brew+channel=cask but live under the `cask:` yaml key."""
    machine_manifest = tmp_path / 'programs.yaml'
    metadata = tmp_path / 'package_metadata.yaml'
    machine_manifest.write_text(
        textwrap.dedent(
            '''
            cask:
              - unnaturalscrollwheels
              - wezterm
            brew:
              - ripgrep
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )
    metadata.write_text('{}\n', encoding='utf-8')

    editor = MachineManifestEditor(machine_manifest_path=machine_manifest, metadata_path=metadata)
    editor.remove_candidate(
        UndeclaredCandidate(
            package_id='unnaturalscrollwheels',
            state='missing',
            manifest=PackageDescriptor(source='brew', channel='cask'),
            detected=PackageDescriptor(source=None),
            target=PackageDescriptor(source='brew', channel='cask'),
        )
    )

    manifest = yaml.safe_load(machine_manifest.read_text(encoding='utf-8'))
    assert manifest['cask'] == ['wezterm']
    assert manifest['brew'] == ['ripgrep']


def test_machine_manifest_editor_preserves_scoped_npm_identity(tmp_path: Path) -> None:
    machine_manifest = tmp_path / 'programs.yaml'
    metadata = tmp_path / 'package_metadata.yaml'
    machine_manifest.write_text('npm: []\n', encoding='utf-8')
    metadata.write_text('{}\n', encoding='utf-8')
    editor = MachineManifestEditor(machine_manifest_path=machine_manifest, metadata_path=metadata)
    target = PackageDescriptor(source='npm', package_name='@playwright/cli')
    editor.add_candidate(UndeclaredCandidate(
        package_id='playwright-cli', state='undeclared',
        manifest=PackageDescriptor(source=None), detected=target, target=target,
    ))
    assert yaml.safe_load(machine_manifest.read_text())['npm'] == ['@playwright/cli']
    assert target.to_dict()['package_name'] == '@playwright/cli'
