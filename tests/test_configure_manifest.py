from __future__ import annotations

from pathlib import Path
import sys
import textwrap

import pytest


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

REPO_ROOT = Path(__file__).resolve().parents[3]

from sysync.configure_manifest import ConfigureManifestError, load_configure_manifest, normalize_configure_manifest


def test_normalize_configure_manifest_coerces_supported_scalar_fields() -> None:
    normalized = normalize_configure_manifest(
        {
            'task1': {
                'checklist': 'single item',
                'run': 'echo setup',
                'verify': 'test -f /tmp/example',
                'deps': 'task2',
            },
            'task2': {'checklist': 'other'},
        }
    )

    assert normalized['task1']['checklist'] == ['single item']
    assert normalized['task1']['run'] == ['echo setup']
    assert normalized['task1']['verify'] == ['test -f /tmp/example']
    assert normalized['task1']['deps'] == ['task2']


def test_normalize_configure_manifest_preserves_nested_checklist_objects() -> None:
    normalized = normalize_configure_manifest(
        {
            'task1': {
                'checklist': {
                    'controls': ['a', 'b'],
                }
            }
        }
    )

    assert normalized['task1']['checklist'] == {'controls': ['a', 'b']}


def test_normalize_configure_manifest_supports_structured_command_specs() -> None:
    normalized = normalize_configure_manifest(
        {
            'dockutil': {
                'run': {
                    'command': 'python3',
                    'args': ['$solorepo/config/setup/config/mac/scripts/manage_dock.py'],
                },
                'verify': {
                    'command': 'python3',
                    'args': ['$solorepo/config/setup/config/mac/scripts/manage_dock.py', '--verify'],
                },
            }
        }
    )

    assert normalized['dockutil']['run'] == ['python3 $solorepo/config/setup/config/mac/scripts/manage_dock.py']
    assert normalized['dockutil']['verify'] == [
        'python3 $solorepo/config/setup/config/mac/scripts/manage_dock.py --verify'
    ]


@pytest.mark.parametrize(
    ('manifest', 'message'),
    [
        ({}, 'No tasks defined'),
        ({'task1': {}}, 'must have at least one property'),
        ({'task1': {'run': 'echo hi'}}, 'missing required verify property'),
        ({'task1': {'checklist': 123}}, 'invalid checklist type'),
        ({'task1': {'checklist': 'x', 'deps': 'missing'}}, 'depends on non-existent task'),
        ({'task1': {'checklist': 'x', 'deps': 'task1'}}, 'cannot depend on itself'),
        ({'task1': {'run': {'args': ['echo', 'hi']}, 'verify': 'test true'}}, 'missing required command property'),
    ],
)
def test_normalize_configure_manifest_rejects_invalid_shapes(
    manifest: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ConfigureManifestError, match=message):
        normalize_configure_manifest(manifest)


def test_load_configure_manifest_rejects_cycles(tmp_path: Path) -> None:
    path = tmp_path / 'configure.yaml'
    path.write_text(
        textwrap.dedent(
            '''
            task1:
              checklist: one
              deps: task2
            task2:
              checklist: two
              deps: task3
            task3:
              checklist: three
              deps: task1
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    with pytest.raises(ConfigureManifestError, match='Circular dependency detected: task1 → task2 → task3 → task1'):
        load_configure_manifest(path)


def test_load_configure_manifest_accepts_valid_dependency_graph(tmp_path: Path) -> None:
    path = tmp_path / 'configure.yaml'
    path.write_text(
        textwrap.dedent(
            '''
            sym:
              run: python3 sym.py --replace
              verify: always
            fish:
              deps: sym
              run:
                - fish setup
              verify:
                - test true
            firefox:
              checklist:
                - login
                - toolbar
            '''
        ).strip()
        + '\n',
        encoding='utf-8',
    )

    normalized = load_configure_manifest(path)

    assert normalized['fish']['deps'] == ['sym']
    assert normalized['sym']['verify'] == 'always'
    assert normalized['firefox']['checklist'] == ['login', 'toolbar']


def test_normalize_configure_manifest_preserves_verify_always_sentinel() -> None:
    normalized = normalize_configure_manifest(
        {
            'sym': {
                'run': 'python3 sym.py --replace',
                'verify': 'always',
            }
        }
    )

    assert normalized['sym']['run'] == ['python3 sym.py --replace']
    assert normalized['sym']['verify'] == 'always'


def test_real_mac_m1_configure_manifest_uses_run_schema() -> None:
    path = REPO_ROOT / 'config/setup/config/mac/configure.yaml'

    normalized = load_configure_manifest(path)

    assert 'automate' not in normalized['sym']
    assert normalized['sym']['verify'] == 'always'
    assert normalized['dockutil']['run'] == [
        'uv run --project $solorepo/config/bin python3 $solorepo/config/setup/config/mac/scripts/manage_dock.py'
    ]
    assert normalized['duti']['verify'] == [
        'uv run --project $solorepo/config/bin python3'
        ' $solorepo/config/setup/config/mac/scripts/manage_duti.py --verify'
    ]


def test_real_windows_configure_manifest_configures_pyenv_before_sym() -> None:
    path = REPO_ROOT / 'config/setup/config/windows/configure.yaml'

    normalized = load_configure_manifest(path)

    assert normalized['pyenv']['run'] == [
        'pwsh -NoProfile -File $env:solorepo/config/setup/config/windows/scripts/configure_pyenv.ps1'
    ]
    assert normalized['pyenv']['verify'] == [
        'pwsh -NoProfile -File'
        ' $env:solorepo/config/setup/config/windows/scripts/configure_pyenv.ps1 -Verify'
    ]
    assert normalized['sym']['deps'] == ['pyenv']
    assert normalized['sym']['run'] == [
        'uv run --project $env:solorepo/config/bin python $env:solorepo/config/symlinks/sym.py --replace'
    ]
