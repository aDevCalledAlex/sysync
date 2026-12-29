from __future__ import annotations

from typing import TYPE_CHECKING

from sysync.manifest_editing import ResolutionCandidate

if TYPE_CHECKING:
    from sysync.extension_reconciler import ExtensionDriftItem

EXTENSION_ACTIONS: tuple[str, ...] = ('add', 'remove', 'skip')


def allowed_package_actions(candidate: ResolutionCandidate) -> tuple[str, ...]:
    """Mirrors ACTION_DEFS/appliesTo gating in projects/sysync-ui/src/Resolve.tsx."""
    if candidate.state in {'correct', 'skipped'}:
        return ('skip', 'remove')
    actions = ['pick', 'skip']
    if candidate.state == 'undeclared':
        actions.append('declare')
        if candidate.supports_uninstall:
            actions.append('uninstall')
    elif candidate.state == 'wrong_source':
        if candidate.supports_machine_resolution:
            actions.extend(('reinstall', 'redeclare'))
    elif candidate.state == 'missing':
        actions.extend(('install', 'undeclare'))
    return tuple(actions)


def allowed_extension_actions(item: 'ExtensionDriftItem') -> tuple[str, ...]:
    if item.state in {'undeclared', 'cache_orphan'}:
        return EXTENSION_ACTIONS
    return ('remove', 'skip')


def allowed_update_actions(candidate: object) -> tuple[str, ...]:
    current = getattr(candidate, 'current_version', '')
    latest = getattr(candidate, 'latest_version', '')
    if current != latest:
        return ('update', 'skip')
    return ('skip',)
