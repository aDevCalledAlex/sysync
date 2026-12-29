from __future__ import annotations

from sysync.package_model import DesiredPackage, PackageAction, PackageMetadata, slugify
from sysync.sources.base import CommandRunnerProtocol, PackageSource, _aliases_for_package
from sysync.sources.winget_table import parse_winget_table


class WingetSource(PackageSource):
    manifest_source = 'winget'
    kind = 'managed'

    def supports_platform(self, platform: str) -> bool:
        return platform == 'windows'

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='winget',
            aliases=_aliases_for_package(normalized_id, meta),
        )

    def discover(self, runner: CommandRunnerProtocol, *, platform: str) -> list[dict[str, object]]:
        result = runner.run(
            ['winget', 'list', '--accept-source-agreements', '--disable-interactivity']
        )
        records: list[dict[str, object]] = []
        for row in parse_winget_table(result.stdout):
            if row.get('Source', '').strip().lower() != 'winget':
                # No source match means winget only knows this package from the local
                # Add/Remove Programs registry entry -- it isn't something winget itself
                # can install/uninstall/upgrade, so it doesn't belong to this source.
                continue
            winget_id = row.get('Id', '').strip()
            if not winget_id:
                continue
            records.append({'id': slugify(winget_id), 'source': 'winget', 'winget_id': winget_id})
        return records

    def build_install_action(self, package: DesiredPackage) -> PackageAction | None:
        return PackageAction(kind='install', source='winget', package_id=package.id)

    def build_uninstall_action(self, record: dict[str, object]) -> PackageAction | None:
        if record.get('source') != 'winget':
            return None
        winget_id = record.get('winget_id') or record['id']
        return PackageAction(kind='uninstall', source='winget', package_id=str(winget_id))
