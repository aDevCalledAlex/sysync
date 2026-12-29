from __future__ import annotations

from dataclasses import replace

from sysync.package_model import DesiredPackage, PackageMetadata
from sysync.sources.catalog import CatalogSource


class ChromeSource(CatalogSource):
    """Declared web apps whose lifecycle belongs to Chrome and the website."""

    def __init__(self) -> None:
        super().__init__('chrome')

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        return replace(
            super().load_desired(package_id, meta, platform=platform),
            skip_reason='ignored: Chrome and the website manage this web app',
        )
