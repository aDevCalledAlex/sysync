from __future__ import annotations

from sysync.package_model import DesiredPackage, PackageAction, PackageMetadata, slugify
from sysync.sources.base import CommandRunnerProtocol, PackageSource, _aliases_for_package


class BrewSource(PackageSource):
    manifest_source = 'brew'
    kind = 'managed'

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='brew',
            channel='formula',
            aliases=_aliases_for_package(normalized_id, meta),
        )

    def discover(self, runner: CommandRunnerProtocol, *, platform: str) -> list[dict[str, object]]:
        installed = [line.strip() for line in runner.run(['brew', 'list', '--formula']).stdout.splitlines() if line.strip()]
        explicit = {line.strip() for line in runner.run(['brew', 'leaves']).stdout.splitlines() if line.strip()}
        return [
            {'id': package_id, 'source': 'brew', 'channel': 'formula', 'explicit': package_id in explicit}
            for package_id in installed
        ]

    def record_matches(self, record: dict[str, object], package: DesiredPackage) -> bool:
        if record['source'] == 'brew' and record.get('channel') != 'formula':
            return False
        return super().record_matches(record, package)

    def build_install_action(self, package: DesiredPackage) -> PackageAction | None:
        return PackageAction(kind='install', source='brew', package_id=package.normalized_id, channel='formula')

    def build_uninstall_action(self, record: dict[str, object]) -> PackageAction | None:
        if record['source'] != 'brew' or record.get('channel') != 'formula':
            return None
        return PackageAction(kind='uninstall', source='brew', package_id=str(record['id']), channel='formula')
