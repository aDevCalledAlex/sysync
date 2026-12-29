from __future__ import annotations

from sysync.package_model import DesiredPackage, PackageAction, PackageMetadata, UrlInstallStep, slugify
from sysync.sources.base import PackageSource, _aliases_for_package


def resolve_install_url(meta: PackageMetadata | None, platform: str) -> str | None:
    if meta is None or meta.url is None:
        return None
    if isinstance(meta.url, str):
        return meta.url
    if isinstance(meta.url, tuple):
        wanted = _url_platform_name(platform)
        for step in meta.url:
            if wanted in step.platforms:
                return step.url
        return None
    return meta.url.get(platform)


def _url_platform_name(platform: str) -> str:
    if platform == 'android-termux':
        return 'linux'
    return platform


class UrlSource(PackageSource):
    manifest_source = 'url'
    kind = 'opaque'

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='url',
            install_url=resolve_install_url(meta, platform),
            aliases=_aliases_for_package(normalized_id, meta),
        )

    def build_install_action(self, package: DesiredPackage) -> PackageAction | None:
        if package.install_url is None:
            return None
        return PackageAction(
            kind='install',
            source='url',
            package_id=package.normalized_id,
            url=package.install_url,
        )
