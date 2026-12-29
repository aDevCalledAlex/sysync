from __future__ import annotations

from sysync.package_model import DesiredPackage, PackageMetadata, slugify
from sysync.sources.base import PackageSource, _aliases_for_package


class ManualSource(PackageSource):
    manifest_source = 'manual'
    kind = 'opaque'

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='manual',
            aliases=_aliases_for_package(normalized_id, meta),
        )
