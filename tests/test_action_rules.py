from __future__ import annotations

from pathlib import Path
import sys


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.action_rules import allowed_extension_actions, allowed_package_actions, allowed_update_actions
from sysync.extension_reconciler import ExtensionDriftItem
from sysync.manifest_editing import PackageDescriptor, ResolutionCandidate


def _candidate(state: str, *, supports_machine_resolution: bool = False, supports_uninstall: bool = False) -> ResolutionCandidate:
    return ResolutionCandidate(
        package_id='pkg',
        state=state,
        manifest=PackageDescriptor(source=None),
        detected=PackageDescriptor(source='brew'),
        target=PackageDescriptor(source='brew'),
        supports_machine_resolution=supports_machine_resolution,
        supports_uninstall=supports_uninstall,
    )


def test_undeclared_without_uninstall_support_gets_pick_declare_skip_only() -> None:
    assert allowed_package_actions(_candidate('undeclared')) == ('pick', 'skip', 'declare')


def test_undeclared_with_uninstall_support_also_gets_uninstall() -> None:
    assert allowed_package_actions(_candidate('undeclared', supports_uninstall=True)) == (
        'pick', 'skip', 'declare', 'uninstall',
    )


def test_wrong_source_without_machine_resolution_only_gets_pick_skip() -> None:
    assert allowed_package_actions(_candidate('wrong_source')) == ('pick', 'skip')


def test_wrong_source_with_machine_resolution_gets_reinstall_and_redeclare() -> None:
    assert allowed_package_actions(_candidate('wrong_source', supports_machine_resolution=True)) == (
        'pick', 'skip', 'reinstall', 'redeclare',
    )


def test_missing_gets_pick_skip_install_undeclare() -> None:
    assert allowed_package_actions(_candidate('missing')) == ('pick', 'skip', 'install', 'undeclare')


def test_correct_package_can_be_removed_or_skipped() -> None:
    assert allowed_package_actions(_candidate('correct', supports_uninstall=True)) == ('skip', 'remove')


def test_extension_actions_are_add_remove_or_skip() -> None:
    item = ExtensionDriftItem(id='foo.bar', name=None, state='undeclared', manifest_present=False)

    assert allowed_extension_actions(item) == ('add', 'remove', 'skip')


def test_correct_extension_can_be_removed_or_skipped() -> None:
    item = ExtensionDriftItem(id='foo.bar', name='Foo', state='correct', manifest_present=True)

    assert allowed_extension_actions(item) == ('remove', 'skip')


def test_outdated_update_can_be_applied_or_skipped() -> None:
    assert allowed_update_actions(type('C', (), {'current_version': '1.0.0', 'latest_version': '2.0.0'})()) == (
        'update',
        'skip',
    )


def test_current_update_row_can_only_be_skipped() -> None:
    assert allowed_update_actions(type('C', (), {'current_version': '1.0.0', 'latest_version': '1.0.0'})()) == ('skip',)
