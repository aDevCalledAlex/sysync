from __future__ import annotations

import datetime as _dt
import re
import subprocess

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx
import yaml

from sysync.package_state import resolve_argv

_VSIX_NAME = re.compile(r'^(?P<id>.+)-(?P<version>\d.*)\.vsix$', re.IGNORECASE)


@dataclass(frozen=True)
class InstalledExtension:
    id: str
    version: str


@dataclass(frozen=True)
class LocalExtensionState:
    vsix_cache_dir: Path
    last_sync_ts: str | None


class ExtensionDetectorProtocol(Protocol):
    def list_installed(self) -> list[InstalledExtension]: ...


class VersionResolverProtocol(Protocol):
    def resolve_latest(self, extension_id: str) -> str | None: ...


class VsixDownloaderProtocol(Protocol):
    def download(self, extension_id: str, version: str, cache_dir: Path) -> Path | None: ...


class ExtensionInstallerProtocol(Protocol):
    def install(self, vsix_path: Path, extension_id: str) -> int: ...
    def uninstall(self, extension_id: str) -> int: ...


def _default_vsix_cache() -> Path:
    return Path.home() / 'Library/Application Support/sysync/vsix-cache'


def _normalize_ts(ts: object) -> str | None:
    if ts is None:
        return None
    if isinstance(ts, _dt.datetime):
        return ts.strftime('%Y-%m-%dT%H:%M:%SZ')
    return str(ts)


def load_local_state(path: Path) -> LocalExtensionState:
    if not path.exists():
        return LocalExtensionState(vsix_cache_dir=_default_vsix_cache(), last_sync_ts=None)
    raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    cache_dir = Path(raw['vsix_cache_dir']).expanduser() if 'vsix_cache_dir' in raw else _default_vsix_cache()
    return LocalExtensionState(vsix_cache_dir=cache_dir, last_sync_ts=_normalize_ts(raw.get('last_sync_ts')))


def save_local_state(path: Path, *, vsix_cache_dir: Path, last_sync_ts: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = {'vsix_cache_dir': str(vsix_cache_dir), 'last_sync_ts': last_sync_ts}
    path.write_text(yaml.safe_dump(raw, sort_keys=False, default_flow_style=False), encoding='utf-8')


def parse_vsix_filename(name: str) -> tuple[str, str] | None:
    match = _VSIX_NAME.fullmatch(name)
    if match is None:
        return None
    return match.group('id').lower(), match.group('version')


def vsix_version_key(version: str) -> tuple[tuple[int, object], ...]:
    parts: list[tuple[int, object]] = []
    for chunk in re.split(r'[.-]', version):
        if chunk.isdigit():
            parts.append((0, int(chunk)))
        else:
            parts.append((1, chunk))
    return tuple(parts)


def list_cached_vsix(cache_dir: Path) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    if not cache_dir.is_dir():
        return found
    for path in cache_dir.glob('*.vsix'):
        parsed = parse_vsix_filename(path.name)
        if parsed is None:
            continue
        ext_id, version = parsed
        found.setdefault(ext_id, []).append(version)
    return {ext_id: sorted(versions, key=vsix_version_key) for ext_id, versions in found.items()}


def prune_old_vsix(cache_dir: Path, extension_id: str, keep_version: str) -> None:
    keep = f'{extension_id}-{keep_version}.vsix'
    for path in cache_dir.glob(f'{extension_id}-*.vsix'):
        if path.name != keep:
            path.unlink()


def prune_to_single_vsix(cache_dir: Path, extension_id: str, preferred_version: str | None = None) -> None:
    ext_id = extension_id.lower()
    versions = list_cached_vsix(cache_dir).get(ext_id, [])
    if not versions:
        return
    keep = preferred_version if preferred_version in versions else max(versions, key=vsix_version_key)
    prune_old_vsix(cache_dir, ext_id, keep)


def remove_cached_vsix(cache_dir: Path, extension_id: str) -> None:
    for path in cache_dir.glob(f'{extension_id}-*.vsix'):
        path.unlink()


def parse_extension_list(output: str) -> list[InstalledExtension]:
    extensions = []
    for line in output.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if '@' in line:
            ext_id, _, version = line.rpartition('@')
            extensions.append(InstalledExtension(id=ext_id.lower(), version=version))
        else:
            extensions.append(InstalledExtension(id=line.lower(), version='unknown'))
    return extensions


class ShellExtensionDetector:
    def __init__(self, editor_binary: str = 'cursor') -> None:
        self._binary = editor_binary

    def list_installed(self) -> list[InstalledExtension]:
        try:
            result = subprocess.run(
                resolve_argv([self._binary, '--list-extensions', '--show-versions']),
                capture_output=True, text=True, check=False,
            )
            return parse_extension_list(result.stdout)
        except FileNotFoundError:
            return []


class MarketplaceVersionResolver:
    _URL = 'https://marketplace.visualstudio.com/_apis/public/gallery/extensionquery'

    def resolve_latest(self, extension_id: str) -> str | None:
        body = {
            'filters': [{'criteria': [{'filterType': 7, 'value': extension_id}]}],
            'flags': 529,
        }
        try:
            response = httpx.post(
                self._URL,
                json=body,
                headers={'Accept': 'application/json;api-version=3.0-preview.1'},
                timeout=10,
            )
            response.raise_for_status()
            data = response.json()
            extensions = data['results'][0]['extensions']
            if not extensions:
                return None
            versions = extensions[0].get('versions', [])
            return versions[0]['version'] if versions else None
        except Exception:
            return None


class MarketplaceVsixDownloader:
    _BASE = 'https://marketplace.visualstudio.com/_apis/public/gallery/publishers'

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client

    def download(self, extension_id: str, version: str, cache_dir: Path) -> Path | None:
        parts = extension_id.split('.', 1)
        if len(parts) != 2:
            return None
        publisher, name = parts
        url = f'{self._BASE}/{publisher}/vsextensions/{name}/{version}/vspackage'
        dest = cache_dir / f'{extension_id}-{version}.vsix'
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            # httpx transparently decompresses gzip/deflate/br Content-Encoding;
            # the marketplace CDN gzips vspackage responses, and plain urllib
            # (used previously) wrote the still-gzipped bytes straight to disk,
            # producing a corrupt .vsix that Cursor/VS Code refused to install.
            stream = (
                self._client.stream('GET', url, timeout=30, follow_redirects=True)
                if self._client is not None
                else httpx.stream('GET', url, timeout=30, follow_redirects=True)
            )
            with stream as response:
                response.raise_for_status()
                with dest.open('wb') as f:
                    for chunk in response.iter_bytes():
                        f.write(chunk)
            return dest
        except Exception:
            if dest.exists():
                dest.unlink()
            return None


class OpenVsxVersionResolver:
    """Cursor's actual marketplace backend (Microsoft's marketplace license restricts
    it to official VS Code builds), so extensions that aren't dual-published there
    still resolve here."""

    _BASE = 'https://open-vsx.org/api'

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client

    def resolve_latest(self, extension_id: str) -> str | None:
        parts = extension_id.split('.', 1)
        if len(parts) != 2:
            return None
        publisher, name = parts
        url = f'{self._BASE}/{publisher}/{name}'
        try:
            get = self._client.get if self._client is not None else httpx.get
            response = get(url, timeout=10)
            response.raise_for_status()
            data = response.json()
            version = data.get('version')
            return str(version) if version is not None else None
        except Exception:
            return None


class OpenVsxVsixDownloader:
    _BASE = 'https://open-vsx.org/api'

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._client = client

    def download(self, extension_id: str, version: str, cache_dir: Path) -> Path | None:
        parts = extension_id.split('.', 1)
        if len(parts) != 2:
            return None
        publisher, name = parts
        dest = cache_dir / f'{extension_id}-{version}.vsix'
        try:
            get = self._client.get if self._client is not None else httpx.get
            metadata_response = get(f'{self._BASE}/{publisher}/{name}/{version}', timeout=10)
            metadata_response.raise_for_status()
            download_url = metadata_response.json()['files']['download']

            cache_dir.mkdir(parents=True, exist_ok=True)
            stream = (
                self._client.stream('GET', download_url, timeout=30, follow_redirects=True)
                if self._client is not None
                else httpx.stream('GET', download_url, timeout=30, follow_redirects=True)
            )
            with stream as response:
                response.raise_for_status()
                with dest.open('wb') as f:
                    for chunk in response.iter_bytes():
                        f.write(chunk)
            return dest
        except Exception:
            if dest.exists():
                dest.unlink()
            return None


class FallbackVersionResolver:
    def __init__(self, resolvers: list[VersionResolverProtocol]) -> None:
        self._resolvers = resolvers

    def resolve_latest(self, extension_id: str) -> str | None:
        for resolver in self._resolvers:
            version = resolver.resolve_latest(extension_id)
            if version is not None:
                return version
        return None


class FallbackVsixDownloader:
    def __init__(self, downloaders: list[VsixDownloaderProtocol]) -> None:
        self._downloaders = downloaders

    def download(self, extension_id: str, version: str, cache_dir: Path) -> Path | None:
        for downloader in self._downloaders:
            result = downloader.download(extension_id, version, cache_dir)
            if result is not None:
                return result
        return None


class ShellExtensionInstaller:
    def __init__(self, editor_binary: str = 'cursor') -> None:
        self._binary = editor_binary

    def install(self, vsix_path: Path, extension_id: str) -> int:
        try:
            result = subprocess.run(
                resolve_argv([self._binary, '--install-extension', str(vsix_path), '--force']),
                capture_output=True, text=True, check=False,
            )
            return result.returncode
        except FileNotFoundError:
            return 1

    def uninstall(self, extension_id: str) -> int:
        try:
            result = subprocess.run(
                resolve_argv([self._binary, '--uninstall-extension', extension_id]),
                capture_output=True, text=True, check=False,
            )
            return result.returncode
        except FileNotFoundError:
            return 1
