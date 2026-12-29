from __future__ import annotations

import json

from sysync.package_model import DesiredPackage, PackageAction, PackageMetadata, slugify
from sysync.sources.base import CommandRunnerProtocol, PackageSource, _aliases_for_package


_IGNORED_GLOBAL_PACKAGES = frozenset({'corepack', 'npm'})


class NpmSource(PackageSource):
    manifest_source = 'npm'
    kind = 'managed'

    def supports_platform(self, platform: str) -> bool:
        return platform in {'mac', 'windows', 'android-termux'}

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='npm',
            aliases=_aliases_for_package(normalized_id, meta),
        )

    def discover(self, runner: CommandRunnerProtocol, *, platform: str) -> list[dict[str, object]]:
        payload = json.loads(runner.run(['npm', 'list', '-g', '--depth=0', '--json']).stdout)
        dependencies = payload.get('dependencies', {})
        if not isinstance(dependencies, dict):
            return []
        records: list[dict[str, object]] = []
        for package_name in sorted(dependencies):
            if package_name in _IGNORED_GLOBAL_PACKAGES:
                continue
            records.append({'id': slugify(package_name), 'source': 'npm', 'package_name': package_name})
        return records

    def build_install_action(self, package: DesiredPackage) -> PackageAction | None:
        return PackageAction(kind='install', source='npm', package_id=package.id)

    def build_uninstall_action(self, record: dict[str, object]) -> PackageAction | None:
        if record['source'] != 'npm':
            return None
        package_name = record.get('package_name')
        return PackageAction(
            kind='uninstall',
            source='npm',
            package_id=str(package_name) if isinstance(package_name, str) else str(record['id']),
        )
