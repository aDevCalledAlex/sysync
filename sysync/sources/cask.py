from __future__ import annotations

from sysync.package_model import DesiredPackage, PackageAction, PackageMetadata, slugify
from sysync.sources.base import CommandRunnerProtocol, PackageSource, _aliases_for_package


class CaskSource(PackageSource):
    manifest_source = 'cask'
    kind = 'managed'

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='brew',
            channel='cask',
            aliases=_aliases_for_package(normalized_id, meta),
        )

    def discover(self, runner: CommandRunnerProtocol, *, platform: str) -> list[dict[str, object]]:
        return [
            {'id': line.strip(), 'source': 'brew', 'channel': 'cask'}
            for line in runner.run(['brew', 'list', '--cask']).stdout.splitlines()
            if line.strip()
        ]

    def record_matches(self, record: dict[str, object], package: DesiredPackage) -> bool:
        if record['source'] == 'brew' and record.get('channel') != 'cask':
            return False
        return super().record_matches(record, package)

    def build_install_action(self, package: DesiredPackage) -> PackageAction | None:
        return PackageAction(kind='install', source='brew', package_id=package.normalized_id, channel='cask')

    def build_uninstall_action(self, record: dict[str, object]) -> PackageAction | None:
        if record['source'] != 'brew' or record.get('channel') != 'cask':
            return None
        return PackageAction(kind='uninstall', source='brew', package_id=str(record['id']), channel='cask')

    def manifest_source_for_record(self, record: dict[str, object]) -> str:
        return 'cask'
