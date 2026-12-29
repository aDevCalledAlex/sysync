from __future__ import annotations

from sysync.package_model import DesiredPackage
from sysync.sources.base import PackageSource, UnmanagedSource
from sysync.sources.brew import BrewSource
from sysync.sources.cask import CaskSource
from sysync.sources.catalog import CatalogSource
from sysync.sources.chrome import ChromeSource
from sysync.sources.ios import IosSource
from sysync.sources.manual import ManualSource
from sysync.sources.mas import MasSource
from sysync.sources.npm import NpmSource
from sysync.sources.nvidia import NvidiaSource
from sysync.sources.pipx import PipxSource
from sysync.sources.rippling import RipplingSource
from sysync.sources.script import ScriptSource
from sysync.sources.url import UrlSource
from sysync.sources.winget import WingetSource


BREW_SOURCE = BrewSource()
CASK_SOURCE = CaskSource()
PIPX_SOURCE = PipxSource()
NPM_SOURCE = NpmSource()
MAS_SOURCE = MasSource()
IOS_SOURCE = IosSource()
URL_SOURCE = UrlSource()
SCRIPT_SOURCE = ScriptSource()
MANUAL_SOURCE = ManualSource()
RIPPLING_SOURCE = RipplingSource()
UNMANAGED_SOURCE = UnmanagedSource()
WINGET_SOURCE = WingetSource()
NVIDIA_SOURCE = NvidiaSource()

MANIFEST_SOURCES: dict[str, PackageSource] = {
    'chrome': ChromeSource(),
    BREW_SOURCE.manifest_source: BREW_SOURCE,
    CASK_SOURCE.manifest_source: CASK_SOURCE,
    PIPX_SOURCE.manifest_source: PIPX_SOURCE,
    NPM_SOURCE.manifest_source: NPM_SOURCE,
    MAS_SOURCE.manifest_source: MAS_SOURCE,
    IOS_SOURCE.manifest_source: IOS_SOURCE,
    SCRIPT_SOURCE.manifest_source: SCRIPT_SOURCE,
    URL_SOURCE.manifest_source: URL_SOURCE,
    MANUAL_SOURCE.manifest_source: MANUAL_SOURCE,
    RIPPLING_SOURCE.manifest_source: RIPPLING_SOURCE,
    WINGET_SOURCE.manifest_source: WINGET_SOURCE,
    NVIDIA_SOURCE.manifest_source: NVIDIA_SOURCE,
    **{name: CatalogSource(name) for name in ('msstore', 'msix', 'steam', 'battlenet', 'ea', 'chocolatey', 'msys2')},
}


def manifest_source(name: str) -> PackageSource:
    try:
        return MANIFEST_SOURCES[name]
    except KeyError as exc:
        raise ValueError(f'Unsupported package source "{name}"') from exc


def manifest_sources() -> tuple[PackageSource, ...]:
    return tuple(MANIFEST_SOURCES.values())


def discovery_sources(*, platform: str) -> tuple[PackageSource, ...]:
    sources = (BREW_SOURCE, CASK_SOURCE, PIPX_SOURCE, NPM_SOURCE, MAS_SOURCE, IOS_SOURCE, UNMANAGED_SOURCE, WINGET_SOURCE, NVIDIA_SOURCE)
    return tuple(source for source in sources if source.supports_platform(platform))


def source_for_desired_package(package: DesiredPackage) -> PackageSource:
    if package.source == 'brew' and package.channel == 'cask':
        return CASK_SOURCE
    return manifest_source(package.source)


def source_for_record(record: dict[str, object]) -> PackageSource:
    if record['source'] == 'brew' and record.get('channel') == 'cask':
        return CASK_SOURCE
    if record['source'] == 'brew':
        return BREW_SOURCE
    if record['source'] == 'unmanaged':
        return UNMANAGED_SOURCE
    return manifest_source(str(record['source']))


def managed_record_sources() -> frozenset[str]:
    return frozenset(
        {
            'brew',
            *(source.manifest_source for source in MANIFEST_SOURCES.values() if source.kind == 'managed' and source.manifest_source != 'cask'),
        }
    )


def is_managed_record(record: dict[str, object]) -> bool:
    return source_for_record(record).kind == 'managed'


def is_opaque_desired(package: DesiredPackage) -> bool:
    return source_for_desired_package(package).kind == 'opaque'


def is_skipped_desired(package: DesiredPackage) -> bool:
    return source_for_desired_package(package).kind == 'skipped'


def manifest_source_for_record(record: dict[str, object]) -> str:
    return source_for_record(record).manifest_source_for_record(record)
