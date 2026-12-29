from __future__ import annotations

from pathlib import Path

from sysync.package_model import DesiredPackage, PackageMetadata, slugify
from sysync.sources.base import CommandRunnerProtocol, PackageSource, _aliases_for_package


class IosSource(PackageSource):
    """iOS/iPadOS apps installed via the App Store, running natively on Apple Silicon Macs.
    A distinct bundle shape from ordinary Mac apps -- the real `Info.plist` lives at
    `<App>.app/Wrapper/<App>.app/Info.plist` (the top-level one is an empty stub) -- and
    `mas` doesn't track them at all, so there's no CLI install/update path; only version
    detection and a "go update this yourself" nudge are possible."""

    manifest_source = 'ios'
    kind = 'managed'

    def __init__(self, app_roots: tuple[Path, ...] | None = None) -> None:
        self._app_roots = app_roots or (Path('/Applications'), Path.home() / 'Applications')

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        normalized_id = slugify(package_id)
        return DesiredPackage(
            id=package_id,
            normalized_id=normalized_id,
            source='ios',
            app_id=meta.app_id if meta else None,
            aliases=_aliases_for_package(normalized_id, meta),
        )

    def discover(self, runner: CommandRunnerProtocol, *, platform: str) -> list[dict[str, object]]:
        records: list[dict[str, object]] = []
        for root in self._app_roots:
            if not root.exists():
                continue
            for app in sorted(root.glob('*.app')):
                wrapper_plists = sorted((app / 'Wrapper').glob('*.app/Info.plist'))
                if not wrapper_plists:
                    continue
                version = _read_plist_string(runner, wrapper_plists[0], 'CFBundleShortVersionString')
                if version is None:
                    continue
                records.append({'id': slugify(app.stem), 'source': 'ios', 'installed_version': version})
        return records


def _read_plist_string(runner: CommandRunnerProtocol, plist_path: Path, key: str) -> str | None:
    try:
        result = runner.run(['/usr/libexec/PlistBuddy', '-c', f'Print :{key}', str(plist_path)])
    except Exception:
        return None
    value = result.stdout.strip()
    return value or None
