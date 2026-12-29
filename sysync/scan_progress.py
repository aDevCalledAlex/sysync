"""Planned scan steps for live UI progress -- full list up front, then per-step status."""

from __future__ import annotations

from sysync.sources.registry import discovery_sources

# Same names `check_outdated_packages` fans out to, plus the separate ios lookup.
OUTDATED_CHECK_SOURCES = ('brew', 'mas', 'npm', 'pipx', 'winget')


def planned_discovery_scan_steps(*, platform: str) -> list[dict[str, str]]:
    return [
        {'id': source.manifest_source, 'label': source.manifest_source}
        for source in discovery_sources(platform=platform)
    ]


def planned_extension_update_scan_steps() -> list[dict[str, str]]:
    return [{'id': 'marketplace', 'label': 'marketplace · updates'}]


def planned_update_scan_steps(*, platform: str) -> list[dict[str, str]]:
    supported_sources = {source.manifest_source for source in discovery_sources(platform=platform)}
    steps = [
        {
            'id': f'detect:{source.manifest_source}',
            'label': f'{source.manifest_source} · installed',
        }
        for source in discovery_sources(platform=platform)
    ]
    for name in OUTDATED_CHECK_SOURCES:
        if name not in supported_sources and not (name == 'brew' and 'cask' in supported_sources):
            continue
        steps.append({'id': f'outdated:{name}', 'label': f'{name} · updates'})
    if 'ios' in supported_sources:
        steps.append({'id': 'outdated:ios', 'label': 'ios · updates'})
    return steps
