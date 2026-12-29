from __future__ import annotations

import json

from sysync.package_model import DesiredPackage, PackageAction, PackageMetadata, slugify
from sysync.sources.base import CommandRunnerProtocol, PackageSource, _aliases_for_package


class PipxSource(PackageSource):
    manifest_source = 'pipx'
    kind = 'managed'

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='pipx',
            aliases=_aliases_for_package(normalized_id, meta),
        )

    def discover(self, runner: CommandRunnerProtocol, *, platform: str) -> list[dict[str, object]]:
        payload = json.loads(runner.run(['pipx', 'list', '--json']).stdout)
        return [{'id': slugify(name), 'source': 'pipx'} for name in sorted(payload.get('venvs', {}))]

    def build_install_action(self, package: DesiredPackage) -> PackageAction | None:
        return PackageAction(kind='install', source='pipx', package_id=package.normalized_id)

    def build_uninstall_action(self, record: dict[str, object]) -> PackageAction | None:
        if record['source'] != 'pipx':
            return None
        return PackageAction(kind='uninstall', source='pipx', package_id=str(record['id']))
