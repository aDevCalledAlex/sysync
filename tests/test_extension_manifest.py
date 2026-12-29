from __future__ import annotations

from pathlib import Path
import sys
import textwrap

SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.extension_manifest import ExtensionEntry, ExtensionManifest, ExtensionManifestEditor, load_extension_manifest


def test_load_returns_empty_manifest_when_file_missing(tmp_path: Path) -> None:
    manifest = load_extension_manifest(tmp_path / 'nonexistent.yaml')

    assert manifest.extensions == ()


def test_load_returns_empty_manifest_when_extensions_key_absent(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text('other_key: []\n', encoding='utf-8')

    manifest = load_extension_manifest(path)

    assert manifest.extensions == ()


def test_load_returns_empty_manifest_when_extensions_list_empty(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text('extensions: []\n', encoding='utf-8')

    manifest = load_extension_manifest(path)

    assert manifest.extensions == ()


def test_load_parses_id_only_entry(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text(
        textwrap.dedent("""\
        extensions:
          - id: esbenp.prettier-vscode
        """),
        encoding='utf-8',
    )

    manifest = load_extension_manifest(path)

    assert len(manifest.extensions) == 1
    assert manifest.extensions[0].id == 'esbenp.prettier-vscode'
    assert manifest.extensions[0].name is None
    assert manifest.extensions[0].reason is None
    assert manifest.extensions[0].references == ()


def test_load_parses_all_optional_fields(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text(
        textwrap.dedent("""\
        extensions:
          - id: esbenp.prettier-vscode
            name: Prettier
            version: 11.0.0
            reason: Default formatter
            references:
              - https://marketplace.visualstudio.com/items?itemName=esbenp.prettier-vscode
        """),
        encoding='utf-8',
    )

    manifest = load_extension_manifest(path)
    entry = manifest.extensions[0]

    assert entry.name == 'Prettier'
    assert entry.version == '11.0.0'
    assert entry.reason == 'Default formatter'
    assert entry.references == ('https://marketplace.visualstudio.com/items?itemName=esbenp.prettier-vscode',)


def test_load_parses_multiple_entries(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text(
        textwrap.dedent("""\
        extensions:
          - id: esbenp.prettier-vscode
          - id: dbaeumer.vscode-eslint
        """),
        encoding='utf-8',
    )

    manifest = load_extension_manifest(path)

    assert [e.id for e in manifest.extensions] == ['esbenp.prettier-vscode', 'dbaeumer.vscode-eslint']


def test_by_id_returns_lowercase_keyed_dict(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text(
        textwrap.dedent("""\
        extensions:
          - id: Esbenp.Prettier-VSCode
            name: Prettier
        """),
        encoding='utf-8',
    )

    manifest = load_extension_manifest(path)

    assert 'esbenp.prettier-vscode' in manifest.by_id()
    assert manifest.by_id()['esbenp.prettier-vscode'].name == 'Prettier'


# --- ExtensionManifestEditor tests ---

def test_editor_appends_id_only_entry(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')

    ExtensionManifestEditor(path).add_extension('dbaeumer.vscode-eslint')

    manifest = load_extension_manifest(path)
    assert [e.id for e in manifest.extensions] == ['esbenp.prettier-vscode', 'dbaeumer.vscode-eslint']


def test_editor_appends_with_name_when_provided(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text('extensions: []\n', encoding='utf-8')

    ExtensionManifestEditor(path).add_extension('esbenp.prettier-vscode', name='Prettier')

    manifest = load_extension_manifest(path)
    assert manifest.extensions[0].name == 'Prettier'


def test_editor_does_not_duplicate_existing_id(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')

    ExtensionManifestEditor(path).add_extension('esbenp.prettier-vscode')

    manifest = load_extension_manifest(path)
    assert len(manifest.extensions) == 1


def test_editor_duplicate_check_is_case_insensitive(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text('extensions:\n  - id: Esbenp.Prettier-VSCode\n', encoding='utf-8')

    ExtensionManifestEditor(path).add_extension('esbenp.prettier-vscode')

    manifest = load_extension_manifest(path)
    assert len(manifest.extensions) == 1


def test_editor_preserves_existing_fields(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text(
        textwrap.dedent("""\
        extensions:
          - id: esbenp.prettier-vscode
            name: Prettier
            reason: Default formatter
        """),
        encoding='utf-8',
    )

    ExtensionManifestEditor(path).add_extension('dbaeumer.vscode-eslint')

    manifest = load_extension_manifest(path)
    assert manifest.extensions[0].name == 'Prettier'
    assert manifest.extensions[0].reason == 'Default formatter'


def test_editor_remove_extension_drops_the_matching_id(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text(
        textwrap.dedent("""\
        extensions:
          - id: esbenp.prettier-vscode
          - id: dbaeumer.vscode-eslint
        """),
        encoding='utf-8',
    )

    ExtensionManifestEditor(path).remove_extension('esbenp.prettier-vscode')

    assert [entry.id for entry in load_extension_manifest(path).extensions] == ['dbaeumer.vscode-eslint']


def test_description_does_not_double_as_reason(tmp_path: Path) -> None:
    path = tmp_path / 'extensions.yaml'
    path.write_text(
        textwrap.dedent("""\
        extensions:
          - id: esbenp.prettier-vscode
            description: Keeps repository formatting deterministic.
        """),
        encoding='utf-8',
    )

    entry = load_extension_manifest(path).extensions[0]

    assert entry.description == 'Keeps repository formatting deterministic.'
    assert entry.reason is None


def test_repository_extension_catalog_has_identity_description_reason_and_links() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    entries = load_extension_manifest(repo_root / 'config/setup/extensions.yaml').extensions

    assert entries
    assert all(entry.name for entry in entries)
    assert all(entry.description for entry in entries)
    assert all(entry.reason for entry in entries)
    assert all(entry.references for entry in entries)
    assert all(entry.changelog_url for entry in entries)
