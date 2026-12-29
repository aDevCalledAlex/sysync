from __future__ import annotations

from abc import ABC
from pathlib import Path
import re
import subprocess
from typing import Any, Protocol

from sysync.package_model import DesiredPackage, PackageAction, PackageMetadata, slugify
from sysync.sources.winget_table import parse_winget_table


class CommandRunnerProtocol(Protocol):
    def run(self, command: list[str]) -> subprocess.CompletedProcess[str]: ...


class PackageSource(ABC):
    manifest_source: str
    kind: str

    def supports_platform(self, platform: str) -> bool:
        return platform == 'mac'

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        raise NotImplementedError

    def discover(self, runner: CommandRunnerProtocol, *, platform: str) -> list[dict[str, Any]]:
        return []

    def record_matches(self, record: dict[str, Any], package: DesiredPackage) -> bool:
        return record['id'] == package.normalized_id or record['id'] in package.aliases

    def build_install_action(self, package: DesiredPackage) -> PackageAction | None:
        return None

    def build_uninstall_action(self, record: dict[str, Any]) -> PackageAction | None:
        return None

    def manifest_source_for_record(self, record: dict[str, Any]) -> str:
        return self.manifest_source

    def sort_key(self, record: dict[str, Any]) -> tuple[str, str, str]:
        return (record['source'], str(record.get('channel') or ''), record['id'])


class UnmanagedSource(PackageSource):
    manifest_source = 'manual'
    kind = 'opaque'

    def supports_platform(self, platform: str) -> bool:
        return platform in {'mac', 'windows'}

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        aliases = _aliases_for_package(normalized_id, meta)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='manual',
            aliases=aliases,
        )

    def discover(self, runner: CommandRunnerProtocol, *, platform: str) -> list[dict[str, Any]]:
        if platform == 'windows':
            return self._discover_windows(runner)
        if platform != 'mac':
            return []
        records: list[dict[str, Any]] = []
        for root in [Path('/Applications'), Path.home() / 'Applications']:
            if not root.exists():
                continue
            for app in sorted(root.glob('*.app')):
                records.append({'id': slugify(app.stem), 'source': 'unmanaged', 'kind': 'gui', 'path': str(app)})

        managed_prefixes = [prefix.resolve() for prefix in [Path('/opt/homebrew'), Path.home() / '.local/pipx', Path.home() / '.pyenv'] if prefix.exists()]
        for root in [Path('/usr/local/bin'), Path.home() / '.local/bin', Path.home() / 'bin']:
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

    def _discover_windows(self, runner: CommandRunnerProtocol) -> list[dict[str, Any]]:
        """Retain known origins even when their lifecycle adapters are unavailable."""
        result = runner.run(['winget', 'list', '--accept-source-agreements', '--disable-interactivity'])
        records: list[dict[str, Any]] = []
        for row in parse_winget_table(result.stdout):
            source = row.get('Source', '').strip().lower()
            if source == 'winget':
                continue
            name = row.get('Name', '').strip()
            if not name:
                continue
            native_id = row.get('Id', '').strip()
            # Driver inventory belongs to the stable NVIDIA source, not a
            # version-bearing ARP identity that changes on every upgrade.
            if re.fullmatch(r'NVIDIA Graphics Driver \d+(?:\.\d+)+', name):
                continue
            origin, record_id = windows_inventory_identity(native_id, name, source)
            record = {'id': record_id, 'source': origin, 'name': name, 'native_id': native_id}
            records.append(record)
        return _dedupe_records(records)

    def manifest_source_for_record(self, record: dict[str, Any]) -> str:
        return 'manual'

    def build_uninstall_action(self, record: dict[str, Any]) -> PackageAction | None:
        # GUI .app bundles and stray CLI binaries (e.g. ~/.local/bin leftovers) both carry a
        # concrete path from discovery -- trash-move that path. Windows ARP-only rows have no
        # path and correctly return None.
        if record.get('kind') not in {'gui', 'cli'}:
            return None
        path = record.get('path')
        if not isinstance(path, str) or not path:
            return None
        return PackageAction(kind='uninstall', source='manual', package_id=str(record['id']), path=path)


def windows_inventory_identity(native_id: str, name: str, source: str) -> tuple[str, str]:
    if source == 'msstore':
        return 'msstore', slugify(native_id)
    if native_id.startswith('MSIX\\'):
        return 'msix', slugify(native_id.removeprefix('MSIX\\').split('_', 1)[0])
    steam = re.search(r'\\Steam App (\d+)$', native_id)
    if steam:
        return 'steam', f'steam-{steam.group(1)}'
    return 'unmanaged', slugify(name)


def _aliases_for_package(normalized_id: str, meta: PackageMetadata | None) -> tuple[str, ...]:
    aliases = [normalized_id]
    if meta and meta.name:
        aliases.append(slugify(meta.name))
    if meta:
        aliases.extend(meta.aliases)
        aliases.extend(meta.discovery_names)
    return tuple(dict.fromkeys(alias for alias in aliases if alias))


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _dedupe_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[tuple[str, Any], ...]] = set()
    output: list[dict[str, Any]] = []
    for record in records:
        key = tuple(sorted(record.items()))
        if key in seen:
            continue
        seen.add(key)
        output.append(record)
    return output


def _is_solorepo_managed_wrapper(path: Path) -> bool:
    try:
        return 'solorepo-user-bin: managed-by=config/bin/install.py' in path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return False
