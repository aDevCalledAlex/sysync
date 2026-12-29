from __future__ import annotations

from sysync.package_model import DesiredPackage, PackageAction, PackageMetadata, ScriptInstallStep, slugify
from sysync.sources.base import PackageSource, _aliases_for_package


def resolve_script_step(meta: PackageMetadata | None, platform: str) -> ScriptInstallStep | None:
    if meta is None:
        return None
    wanted = _script_platform_name(platform)
    for step in meta.script:
        if wanted in step.platforms:
            return step
    return None


def _script_platform_name(platform: str) -> str:
    if platform == 'android-termux':
        return 'linux'
    return platform


class ScriptSource(PackageSource):
    manifest_source = 'script'
    kind = 'opaque'

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        step = resolve_script_step(meta, platform)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='script',
            install_script_shell=step.shell if step else None,
            install_script_cmd=step.cmd if step else None,
            aliases=_aliases_for_package(normalized_id, meta),
        )

    def build_install_action(self, package: DesiredPackage) -> PackageAction | None:
        if package.install_script_shell is None or package.install_script_cmd is None:
            return None
        return PackageAction(
            kind='install',
            source='script',
            package_id=package.normalized_id,
            shell=package.install_script_shell,
            cmd=package.install_script_cmd,
        )
