from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
import json
from pathlib import Path
import shutil
import subprocess
from threading import Lock
from typing import Any, Callable

import yaml

from sysync.doc_links import derive_doc_url
from sysync.package_model import DesiredPackage, PackageMetadata, ScriptInstallStep, UrlInstallStep, slugify
from sysync.profiles import SetupProfile, get_profile
from sysync.sources.base import _dedupe_records
from sysync.sources.registry import (
    BREW_SOURCE,
    CASK_SOURCE,
    MAS_SOURCE,
    NPM_SOURCE,
    PIPX_SOURCE,
    discovery_sources,
    is_managed_record,
    is_opaque_desired,
    is_skipped_desired,
    manifest_source,
    source_for_desired_package,
)


def resolve_argv(command: list[str], *, env: dict[str, str] | None = None) -> list[str]:
    """Resolve PATHEXT wrappers (npm.cmd) that CreateProcess cannot find as a bare name."""
    name = command[0]
    if Path(name).name != name:
        return command
    path = None if env is None else env.get('PATH')
    found = shutil.which(name, path=path)
    return [found, *command[1:]] if found else command


class CommandRunner:
    def run(self, command: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(resolve_argv(command, env=env), check=True, text=True, capture_output=True, env=env)


@dataclass(frozen=True)
class PackageStatePaths:
    machine_manifest: Path
    metadata: Path


def load_package_metadata(metadata_path: Path | None) -> dict[str, PackageMetadata]:
    if metadata_path is None or not metadata_path.exists():
        return {}

    raw = yaml.safe_load(metadata_path.read_text(encoding='utf-8')) or {}
    metadata: dict[str, PackageMetadata] = {}
    for package_id, value in raw.items():
        if isinstance(value, list):
            spec = {'url': value}
        elif isinstance(value, dict):
            spec = dict(value)
        elif isinstance(value, str):
            spec = {'url': value}
        else:
            spec = {}
        aliases = tuple(slugify(alias) for alias in spec.get('aliases', ()))
        discovery_names = tuple(slugify(name) for name in spec.get('discovery_names', ()))
        ignore_on = tuple(spec.get('ignore_on', ()))
        script_entries = tuple(
            ScriptInstallStep(
                shell=str(entry['shell']),
                cmd=str(entry['cmd']),
                platforms=tuple(str(platform) for platform in entry.get('platforms', ())),
            )
            for entry in spec.get('script', ())
        )
        raw_url = spec.get('url')
        url_value: str | dict[str, str] | tuple[UrlInstallStep, ...] | None
        if isinstance(raw_url, list):
            url_value = tuple(
                UrlInstallStep(
                    url=str(entry['url']),
                    platforms=tuple(str(platform) for platform in entry.get('platforms', ())),
                )
                for entry in raw_url
            )
        else:
            url_value = raw_url
        metadata[package_id] = PackageMetadata(
            package_id=package_id,
            name=spec.get('name'),
            app_id=spec.get('app_id'),
            aliases=aliases,
            discovery_names=discovery_names,
            managed_by=spec.get('managed_by'),
            ignore_on=ignore_on,
            url=url_value,
            script=script_entries,
            description=spec.get('description'),
            reason=spec.get('reason'),
            doc_url=spec.get('doc_url'),
            changelog_url=spec.get('changelog_url'),
            requires_manual_update=bool(spec.get('requires_manual_update', False)),
            inventory_only_on=tuple(spec.get('inventory_only_on', ())),
            windows_inventory=spec.get('windows_inventory'),
        )
    return metadata


def _canonical_id_for_record(record_id: str, metadata: dict[str, PackageMetadata]) -> str:
    normalized = slugify(record_id)

    # An exact package id is authoritative. Display names and aliases are fallbacks and
    # must not steal a record from another package merely because metadata ordering changed.
    for package_id in metadata:
        if normalized == slugify(package_id):
            return slugify(package_id)

    for package_id, meta in metadata.items():
        candidate_ids: list[str] = []
        if meta.name:
            candidate_ids.append(slugify(meta.name))
        candidate_ids.extend(meta.aliases)
        candidate_ids.extend(meta.discovery_names)
        if normalized in candidate_ids:
            return slugify(package_id)
    return normalized


def load_machine_manifest(
    machine_manifest_path: Path,
    metadata_by_id: dict[str, PackageMetadata],
    *,
    platform: str = 'mac',
) -> dict[str, DesiredPackage]:
    raw = yaml.safe_load(machine_manifest_path.read_text(encoding='utf-8')) or {}
    desired: dict[str, DesiredPackage] = {}

    for source, package_ids in raw.items():
        if not isinstance(package_ids, list):
            raise ValueError(f'{machine_manifest_path}: source "{source}" must be a list')
        handler = manifest_source(source)
        for package_id in package_ids or ():
            meta = metadata_by_id.get(package_id)
            package = handler.load_desired(package_id, meta, platform=platform)
            if meta and platform in meta.inventory_only_on:
                package = replace(package, skip_reason='inventory only on this platform')
            elif source == 'manual' and platform == 'windows':
                package = replace(package, skip_reason='manual Windows lifecycle adapter is not implemented')
            elif platform == 'windows' and source in {'url', 'pipx', 'brew', 'cask', 'mas', 'ios'}:
                package = replace(package, skip_reason=f'{source} lifecycle adapter is not supported on Windows')
            desired[package_id] = package

    return desired


def collect_brew_formulas(runner: CommandRunner) -> list[dict[str, Any]]:
    return BREW_SOURCE.discover(runner, platform='mac')


def collect_brew_casks(runner: CommandRunner) -> list[dict[str, Any]]:
    return CASK_SOURCE.discover(runner, platform='mac')


def collect_pipx(runner: CommandRunner) -> list[dict[str, Any]]:
    return PIPX_SOURCE.discover(runner, platform='mac')


def collect_npm(runner: CommandRunner, *, platform: str = 'mac') -> list[dict[str, Any]]:
    return NPM_SOURCE.discover(runner, platform=platform)


def collect_mas(runner: CommandRunner) -> list[dict[str, Any]]:
    return MAS_SOURCE.discover(runner, platform='mac')


def collect_unmanaged_gui_mac(search_roots: list[Path]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for root in search_roots:
        if not root.exists():
            continue
        for app in sorted(root.glob('*.app')):
            records.append({'id': slugify(app.stem), 'source': 'unmanaged', 'kind': 'gui', 'path': str(app)})
    return _dedupe_records(records)


def collect_unmanaged_cli(search_roots: list[Path], managed_prefixes: list[Path]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    managed_prefixes = [prefix.resolve() for prefix in managed_prefixes if prefix.exists()]
    for root in search_roots:
        if not root.exists():
            continue
        for entry in sorted(root.iterdir()):
            if entry.name.startswith('.') or entry.is_dir():
                continue
            resolved = entry.resolve() if entry.is_symlink() else entry
            if any(_is_within(resolved, prefix) for prefix in managed_prefixes):
                continue
            if _is_solorepo_managed_wrapper(entry):
                continue
            if not entry.is_symlink() and not entry.stat().st_mode & 0o111:
                continue
            records.append({'id': slugify(entry.name), 'source': 'unmanaged', 'kind': 'cli', 'path': str(entry)})
    return _dedupe_records(records)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False

def _is_solorepo_managed_wrapper(path: Path) -> bool:
    try:
        return 'solorepo-user-bin: managed-by=config/bin/install.py' in path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return False


def build_report(
    desired_packages: dict[str, DesiredPackage],
    discovered_records: list[dict[str, Any]],
    *,
    metadata: dict[str, PackageMetadata],
    platform: str,
) -> dict[str, Any]:
    transformed = _apply_discovered_metadata(discovered_records, metadata, platform, desired_packages)
    declared_items = [
        _build_declared_item(package, transformed, metadata.get(package.id))
        for package in desired_packages.values()
        if package.source != 'chrome'
    ]
    undeclared_items = _build_undeclared_items(desired_packages, transformed)
    items = sorted(declared_items + undeclared_items, key=lambda item: item['id'])
    summary = {state: 0 for state in ('correct', 'missing', 'wrong_source', 'multi_source', 'undeclared', 'skipped')}
    for item in items:
        summary[item['state']] += 1
    return {'summary': summary, 'items': items}


def _apply_discovered_metadata(
    records: list[dict[str, Any]],
    metadata: dict[str, PackageMetadata],
    platform: str,
    desired_packages: dict[str, DesiredPackage],
) -> list[dict[str, Any]]:
    active_ids = set(desired_packages)
    active_metadata = {
        package_id: meta
        for package_id, meta in metadata.items()
        if package_id in active_ids
        or (meta.managed_by is not None and meta.managed_by in active_ids)
        or platform in meta.ignore_on
    }
    transformed: list[dict[str, Any]] = []
    for record in records:
        canonical_id = _canonical_id_for_record(record['id'], active_metadata)
        record = {**record, 'id': canonical_id}
        if record['source'] == 'chrome' or any(
            package.source == 'chrome' and _record_matches_package(record, package)
            for package in desired_packages.values()
        ):
            continue
        meta = next((meta for key, meta in active_metadata.items() if slugify(key) == canonical_id), None)
        if platform == 'windows' and record['source'] == 'unmanaged' and meta and meta.windows_inventory:
            observed = meta.windows_inventory
            if observed.get('native_id') == record.get('native_id') and observed.get('source') in {'battlenet', 'ea'}:
                record = {**record, 'source': observed['source']}
        if meta and platform in meta.ignore_on:
            continue
        if meta and meta.managed_by:
            record = {**record, 'id': slugify(meta.managed_by)}
        transformed.append(record)
    return _dedupe_records(transformed)


def _build_declared_item(
    package: DesiredPackage,
    discovered_records: list[dict[str, Any]],
    meta: PackageMetadata | None = None,
) -> dict[str, Any]:
    matches = [record for record in discovered_records if _record_matches_package(record, package)]
    if any(is_managed_record(match) for match in matches):
        matches = [match for match in matches if match['source'] != 'unmanaged']
    matched_sources = list(dict.fromkeys(match['source'] for match in matches))
    wrong_sources = sorted(source for source in matched_sources if source != package.source)

    if package.skip_reason or is_skipped_desired(package):
        state = 'skipped'
    elif not matched_sources:
        state = 'missing'
    elif is_opaque_desired(package) and matched_sources == ['unmanaged']:
        state = 'correct'
    elif matched_sources == [package.source]:
        state = 'correct'
    elif package.source in matched_sources:
        state = 'multi_source'
    else:
        state = 'wrong_source'

    item: dict[str, Any] = {
        'id': package.id,
        'desired_source': package.source,
        'matched_sources': matched_sources,
        'state': state,
    }
    if package.skip_reason:
        item['skip_reason'] = package.skip_reason
    if package.channel is not None:
        item['desired_channel'] = package.channel
    if wrong_sources:
        item['wrong_sources'] = wrong_sources

    brew_formula_match = next(
        (
            match
            for match in matches
            if match['source'] == 'brew' and match.get('channel') == 'formula'
        ),
        None,
    )
    if brew_formula_match is not None:
        item['install_reason'] = 'explicit' if brew_formula_match.get('explicit', True) else 'dependency'

    item['display_name'] = meta.name if meta else None
    item['description'] = meta.description if meta else None
    item['reason'] = meta.reason if meta else None
    item['doc_url'] = (meta.doc_url if meta else None) or derive_doc_url(
        package.source, package.id, channel=package.channel, app_id=package.app_id,
    )
    item['changelog_url'] = meta.changelog_url if meta else None

    return item


def _build_undeclared_items(
    desired_packages: dict[str, DesiredPackage],
    discovered_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    matched_indexes: set[int] = set()
    for package in desired_packages.values():
        for index, record in enumerate(discovered_records):
            if _record_matches_package(record, package):
                matched_indexes.add(index)

    grouped: dict[str, set[str]] = {}
    for index, record in enumerate(discovered_records):
        if index in matched_indexes:
            continue
        if record['source'] == 'unmanaged':
            has_managed = any(
                other['id'] == record['id'] and is_managed_record(other)
                for other in discovered_records
            )
            if has_managed:
                continue
        if record['source'] == 'brew' and record.get('channel') == 'formula' and not record.get('explicit', True):
            continue
        grouped.setdefault(record['id'], set()).add(record['source'])

    return [
        {
            'id': package_id,
            'desired_source': None,
            'matched_sources': sorted(sources),
            'state': 'undeclared',
        }
        for package_id, sources in sorted(grouped.items())
    ]


def _record_matches_package(record: dict[str, Any], package: DesiredPackage) -> bool:
    return source_for_desired_package(package).record_matches(record, package)


def collect_current_state(
    machine_manifest_path: Path,
    metadata_path: Path | None = None,
    runner: CommandRunner | None = None,
    platform: str = 'mac',
) -> dict[str, Any]:
    runner = runner or CommandRunner()
    metadata = load_package_metadata(metadata_path)
    desired = load_machine_manifest(machine_manifest_path, metadata, platform=platform)
    discovered = _discover_current_records(runner, platform=platform)
    return build_report(desired, discovered, metadata=metadata, platform=platform)


def collect_current_state_details(
    machine_manifest_path: Path,
    metadata_path: Path | None = None,
    runner: CommandRunner | None = None,
    platform: str = 'mac',
    *,
    on_source_checked: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    runner = runner or CommandRunner()
    metadata = load_package_metadata(metadata_path)
    desired = load_machine_manifest(machine_manifest_path, metadata, platform=platform)
    discovered = _discover_current_records(runner, platform=platform, on_source_checked=on_source_checked)
    transformed = _apply_discovered_metadata(discovered, metadata, platform, desired)
    report = build_report(desired, discovered, metadata=metadata, platform=platform)
    return {
        'report': report,
        'desired_packages': desired,
        'discovered_records': transformed,
        'metadata': metadata,
    }


def default_paths(config_setup_root: Path, *, profile_name: str = 'mac') -> PackageStatePaths:
    profile = get_profile(config_setup_root, profile_name)
    return PackageStatePaths(
        machine_manifest=profile.machine_manifest,
        metadata=config_setup_root / 'package_metadata.yaml',
    )


def package_state_paths_for_profile(profile: SetupProfile, *, config_setup_root: Path) -> PackageStatePaths:
    return PackageStatePaths(
        machine_manifest=profile.machine_manifest,
        metadata=config_setup_root / 'package_metadata.yaml',
    )

def _discover_current_records(
    runner: CommandRunner,
    *,
    platform: str,
    on_source_checked: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    # Both Windows collectors read the same inventory. Concurrent winget queries
    # can produce inconsistent source matches, falsely marking packages missing.
    runner = _DiscoveryRunner(runner)
    sources = discovery_sources(platform=platform)
    records: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(8, len(sources)) or 1) as pool:
        futures = {pool.submit(source.discover, runner, platform=platform): source for source in sources}
        for future in as_completed(futures):
            source = futures[future]
            try:
                records.extend(future.result())
            except Exception:
                pass
            if on_source_checked is not None:
                on_source_checked(source.manifest_source)
    return _dedupe_records(records)


class _DiscoveryRunner(CommandRunner):
    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner
        self._winget_lock = Lock()
        self._winget_list: subprocess.CompletedProcess[str] | None = None

    def run(self, command: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        if command != ['winget', 'list', '--accept-source-agreements', '--disable-interactivity']:
            return self._runner.run(command) if env is None else self._runner.run(command, env=env)
        with self._winget_lock:
            if self._winget_list is None:
                self._winget_list = self._runner.run(command)
            return self._winget_list


class PackageStateReconciler:
    def __init__(
        self,
        *,
        machine_manifest_path: Path,
        metadata_path: Path,
        runner: CommandRunner | None = None,
        platform: str = 'mac',
    ) -> None:
        self._machine_manifest_path = machine_manifest_path
        self._metadata_path = metadata_path
        self._runner = runner or CommandRunner()
        self._platform = platform

    def status(self) -> dict[str, object]:
        report = collect_current_state(
            self._machine_manifest_path,
            metadata_path=self._metadata_path,
            runner=self._runner,
            platform=self._platform,
        )
        return {
            'has_drift': any(
                report['summary'][state] > 0 for state in ('missing', 'wrong_source', 'multi_source', 'undeclared')
            ),
            'report': report,
        }

    def sync(self) -> int:
        return 0

    def verify(self) -> dict[str, object]:
        return self.status()


def format_report_json(report: dict[str, Any]) -> str:
    return json.dumps(report, separators=(',', ':'), sort_keys=True)


def format_report_plain(report: dict[str, Any], rich_available: bool) -> str:
    lines = [
        'Program State Diff',
        '',
        'Summary',
        f"  correct: {report['summary']['correct']}",
        f"  missing: {report['summary']['missing']}",
        f"  wrong_source: {report['summary']['wrong_source']}",
        f"  multi_source: {report['summary']['multi_source']}",
        f"  undeclared: {report['summary']['undeclared']}",
        f"  skipped: {report['summary']['skipped']}",
        '',
    ]
    if not rich_available:
        lines.extend(['Note: rich is not available; showing plain output.', ''])
    for state in ('missing', 'wrong_source', 'multi_source', 'undeclared'):
        state_items = [item for item in report['items'] if item['state'] == state]
        if not state_items:
            continue
        lines.append(state)
        for item in state_items:
            desired = item['desired_source'] or '(undeclared)'
            matched = ', '.join(item['matched_sources']) or '(none)'
            lines.append(f'  - {item["id"]}: desired={desired} matched={matched}')
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'


def print_report_human(report: dict[str, Any]) -> None:
    try:
        from rich.console import Console
        from rich.table import Table
    except ImportError:
        print(format_report_plain(report, rich_available=False), end='')
        return

    console = Console()
    summary = Table(title='Program State Diff')
    summary.add_column('State')
    summary.add_column('Count', justify='right')
    for state in ('correct', 'missing', 'wrong_source', 'multi_source', 'undeclared', 'skipped'):
        summary.add_row(state, str(report['summary'][state]))
    console.print(summary)

    details = [item for item in report['items'] if item['state'] != 'correct']
    if not details:
        return
    table = Table(title='Non-correct Items')
    table.add_column('ID')
    table.add_column('State')
    table.add_column('Desired')
    table.add_column('Matched')
    for item in details:
        table.add_row(
            item['id'],
            item['state'],
            item['desired_source'] or '(undeclared)',
            ', '.join(item['matched_sources']) or '(none)',
        )
    console.print(table)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument('machine_manifest')
    parser.add_argument('--metadata', default=str(Path(__file__).resolve().parents[3] / 'package_metadata.yaml'))
    parser.add_argument('--json', action='store_true', dest='json_output')
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    metadata_path = Path(args.metadata)
    report = collect_current_state(Path(args.machine_manifest), metadata_path=metadata_path)
    if args.json_output:
        print(format_report_json(report))
        return 0
    print_report_human(report)
    return 0
