from __future__ import annotations

from sysync.package_model import DesiredPackage, PackageMetadata, slugify
from sysync.sources.base import PackageSource, _aliases_for_package


class CatalogSource(PackageSource):
    """Known installation origin whose lifecycle adapter is not implemented yet."""

    kind = 'skipped'

    def __init__(self, name: str) -> None:
        self.manifest_source = name

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source=self.manifest_source,
            aliases=_aliases_for_package(normalized_id, meta),
            skip_reason=f'{self.manifest_source} adapter is not implemented',
        )
