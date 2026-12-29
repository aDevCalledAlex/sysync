from __future__ import annotations

import re

from sysync.package_model import DesiredPackage, PackageAction, PackageMetadata, slugify
from sysync.sources.base import CommandRunnerProtocol, PackageSource, _aliases_for_package


class MasSource(PackageSource):
    manifest_source = 'mas'
    kind = 'managed'

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='mas',
            app_id=meta.app_id if meta else None,
            aliases=_aliases_for_package(normalized_id, meta),
        )

    def discover(self, runner: CommandRunnerProtocol, *, platform: str) -> list[dict[str, object]]:
        records: list[dict[str, object]] = []
        for line in runner.run(['mas', 'list']).stdout.splitlines():
            match = re.match(r'^(?P<app_id>\d+)\s+(?P<name>.+?)\s+\([^)]+\)$', line.strip())
            if not match:
                continue
            records.append(
                {
                    'id': slugify(match.group('name')),
                    'source': 'mas',
                    'app_id': int(match.group('app_id')),
                }
            )
        return records

    def record_matches(self, record: dict[str, object], package: DesiredPackage) -> bool:
        if record['source'] == 'mas':
            return package.app_id is not None and record.get('app_id') == package.app_id
        # A non-mas record (e.g. a manually-installed copy) can still be the same
        # package installed via the wrong channel; fall back to id/alias matching
        # so it surfaces as wrong_source instead of a separate missing+undeclared pair.
        return super().record_matches(record, package)

    def build_install_action(self, package: DesiredPackage) -> PackageAction | None:
        if package.app_id is None:
            return None
        return PackageAction(
            kind='install',
            source='mas',
            package_id=package.normalized_id,
            app_id=package.app_id,
        )

    def build_uninstall_action(self, record: dict[str, object]) -> PackageAction | None:
        app_id = record.get('app_id')
        if record['source'] != 'mas' or not isinstance(app_id, int):
            return None
        return PackageAction(
            kind='uninstall',
            source='mas',
            package_id=str(record['id']),
            app_id=app_id,
        )
