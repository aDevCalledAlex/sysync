from __future__ import annotations

import dataclasses
from dataclasses import dataclass
import re
from typing import Callable, Literal

from sysync.sources.base import CommandRunnerProtocol


def _default_normalize(version: str) -> tuple[int, ...]:
    return tuple(int(group) for group in re.findall(r'\d+', version))


def _prefix_normalize(limit: int, *, before_first_comma: bool = False) -> Callable[[str], tuple[int, ...]]:
    """Some vendors cram extra, non-comparable data (a release date, a build hash) into the
    same version string brew reports -- keep only the first `limit` numeric groups (and,
    for displaylink/philips-hue-sync, only the part before the first comma) so the
    comparison lines up with what the program's own files can actually tell us."""

    def normalize(version: str) -> tuple[int, ...]:
        head = version.split(',')[0] if before_first_comma else version
        groups = re.findall(r'\d+', head)
        return tuple(int(group) for group in groups[:limit])

    return normalize


@dataclass(frozen=True)
class VersionAdapter:
    """Reads a package's real, installed version directly from the OS (a pkgutil receipt or
    an app bundle's Info.plist) instead of trusting Homebrew's own Caskroom bookkeeping,
    which can permanently desync for `pkg`-installed casks once the underlying software
    self-updates outside Homebrew's awareness (confirmed via `displaylink`). Only ever used
    to *drop* a false-positive "outdated" reading -- never to relax the
    requires_manual_update gate on actually applying an update, since these installs may
    still need interactive authorization regardless of the version-desync question."""

    kind: Literal['pkgutil', 'app_bundle']
    identifier: str  # pkgutil receipt id, or path to the .app bundle
    field: str = 'CFBundleShortVersionString'  # app_bundle only; some need CFBundleVersion instead
    normalize: Callable[[str], tuple[int, ...]] = dataclasses.field(default=_default_normalize)


def read_real_version(adapter: VersionAdapter, runner: CommandRunnerProtocol) -> str | None:
    """Fails open (returns None) on any error -- a missing receipt, a moved/uninstalled
    app, or an unexpected plist shape must never be mistaken for "proven already current";
    the candidate stays visible (and manual-flagged) exactly as if no adapter existed."""
    try:
        if adapter.kind == 'pkgutil':
            result = runner.run(['pkgutil', '--pkg-info', adapter.identifier])
            for line in result.stdout.splitlines():
                if line.startswith('version:'):
                    return line.split(':', 1)[1].strip()
            return None
        result = runner.run(
            ['/usr/libexec/PlistBuddy', '-c', f'Print :{adapter.field}', f'{adapter.identifier}/Contents/Info.plist']
        )
        version = result.stdout.strip()
        return version or None
    except Exception:
        return None


def is_already_current(adapter: VersionAdapter, real_version: str, target_version: str) -> bool:
    real_tuple = adapter.normalize(real_version)
    target_tuple = adapter.normalize(target_version)
    length = max(len(real_tuple), len(target_tuple))
    real_padded = real_tuple + (0,) * (length - len(real_tuple))
    target_padded = target_tuple + (0,) * (length - len(target_tuple))
    return real_padded >= target_padded


VERSION_ADAPTERS: dict[str, VersionAdapter] = {
    # brew: "16.1,2026-05" (date-suffixed) vs pkgutil "16.1.25" -- compare major.minor only.
    'displaylink': VersionAdapter(
        kind='pkgutil',
        identifier='com.displaylink.displaylinkmanagerapp',
        normalize=_prefix_normalize(2, before_first_comma=True),
    ),
    'karabiner-elements': VersionAdapter(kind='pkgutil', identifier='org.pqrs.Karabiner-Elements'),
    'microsoft-word': VersionAdapter(kind='pkgutil', identifier='com.microsoft.package.Microsoft_Word.app'),
    'microsoft-excel': VersionAdapter(kind='pkgutil', identifier='com.microsoft.package.Microsoft_Excel.app'),
    'nordvpn': VersionAdapter(kind='pkgutil', identifier='com.nordvpn.macos'),
    # brew: "26.113.0614.0004" vs pkgutil "26.113.614" -- the trailing build id isn't
    # reported by the receipt at all, so only the first 3 groups are comparable.
    'onedrive': VersionAdapter(kind='pkgutil', identifier='com.microsoft.OneDrive', normalize=_prefix_normalize(3)),
    # brew: "1.13.1.83,<hash>,83" vs pkgutil "1.13.1fc83" -- same release+build, different
    # vendor formatting; compare the leading major.minor.patch only.
    'philips-hue-sync': VersionAdapter(
        kind='pkgutil', identifier='com.lighting.huesync', normalize=_prefix_normalize(3, before_first_comma=True)
    ),
    'zoom': VersionAdapter(kind='pkgutil', identifier='us.zoom.pkg.videomeeting'),
}
