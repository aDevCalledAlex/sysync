from __future__ import annotations

from rich.text import Text

from sysync.manifest_editing import PackageDescriptor, ResolutionCandidate


def descriptor_label(descriptor: PackageDescriptor) -> str:
    if descriptor.source is None:
        return 'missing'
    if descriptor.source == 'mas':
        return f'mas id {descriptor.app_id}' if descriptor.app_id is not None else 'mas'
    if descriptor.source == 'url':
        return f'url {descriptor.url}' if descriptor.url else 'url'
    if descriptor.source == 'script':
        return 'script'
    if descriptor.source == 'brew' and descriptor.channel == 'cask':
        return 'cask'
    if descriptor.channel is None:
        return descriptor.source
    return f'{descriptor.source}:{descriptor.channel}'


def resolution_label(candidate: ResolutionCandidate, action: str, target: PackageDescriptor | None = None) -> str:
    if action == 'manifest':
        chosen = target or candidate.target
        return f'manifest {descriptor_label(chosen)}'
    if action == 'machine':
        return f'machine {descriptor_label(candidate.manifest)}'
    return 'skip'


def available_manifest_sources(candidate: ResolutionCandidate) -> tuple[str, ...]:
    target_source = candidate.target.source
    if target_source == 'brew' and candidate.target.channel == 'cask':
        target_source = 'cask'
    sources: list[str] = [target_source] if target_source is not None else []
    if candidate.target.app_id is not None and 'mas' not in sources:
        sources.append('mas')
    return tuple(sources)


def resolution_summary(candidates: list[ResolutionCandidate], decisions: dict[str, str]) -> str:
    counts = {'manifest': 0, 'machine': 0, 'skip': 0}
    for candidate in candidates:
        action = decisions.get(candidate.package_id, 'skip')
        counts[action] = counts.get(action, 0) + 1
    return f"Manifest<-Detected {counts['manifest']}  Machine<-Manifest {counts['machine']}  Skip {counts['skip']}"


def action_text(action: str) -> Text:
    styles = {
        'manifest': 'bold #22c55e',
        'machine': 'bold #38bdf8',
        'skip': '#94a3b8',
    }
    return Text(action, style=styles.get(action, 'white'))
