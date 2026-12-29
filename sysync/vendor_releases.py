"""Read-only checks against verified vendor release feeds.

No installer is downloaded or executed. A newer local build is unknown, rather
than evidence that a possibly different channel is current.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re

import httpx
import yaml


GITHUB_FEEDS = {
    'RustDesk.RustDesk': 'rustdesk/rustdesk',
    'w3champions': 'w3champions/launcher-e-release',
    'a1111-web-ui-autoinstaller': 'EmpireMediaScience/A1111-Web-UI-Installer',
}


@dataclass(frozen=True)
class VendorReleaseCheck:
    package_id: str
    status: str
    installed_version: str | None
    latest_version: str | None = None
    release_url: str | None = None
    reason: str | None = None
    installer_url: str | None = None
    installer_sha256: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _version(value: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r'[vV]?(\d+(?:\.\d+)+)', value.strip())
    if not match:
        return None
    parts = tuple(int(part) for part in match[1].split('.'))
    while len(parts) > 1 and parts[-1] == 0:
        parts = parts[:-1]
    return parts


def compare_release(package_id: str, installed: str | None, latest: str, url: str) -> VendorReleaseCheck:
    current_parts = _version(installed) if installed else None
    latest_parts = _version(latest)
    if current_parts is None or latest_parts is None:
        return VendorReleaseCheck(package_id, 'unknown', installed, latest, url, 'Installed or release version cannot be compared.')
    if current_parts > latest_parts:
        return VendorReleaseCheck(package_id, 'unknown', installed, latest, url, 'Installed build is newer than this feed; verify channel and product identity.')
    return VendorReleaseCheck(package_id, 'update_available' if current_parts < latest_parts else 'current', installed, latest, url)


def check_audio_release(package_id: str, installed_version: str | None, client: httpx.Client) -> VendorReleaseCheck:
    """Strict product/edition checks; changed page/feed shapes stay unknown."""
    urls = {
        'equalizer-apo': 'https://sourceforge.net/projects/equalizerapo/best_release.json',
        'voicemeeter-the-virtual-mixing-console': 'https://vb-audio.com/Voicemeeter/banana.htm',
        'peace': 'https://sourceforge.net/projects/peace-equalizer-apo-extension/files/',
        'nvidia-app-11-0-5-420': 'https://www.nvidia.com/en-us/software/nvidia-app/',
        'dirac-live': 'https://www.dirac.com/resources/downloads',
        'minidsp-device-console': 'https://app.minidsp.com/deviceconsole/production-mode/ionic_electron/latest.yml',
        'turn-up': 'https://2onuuro5f4.execute-api.us-east-1.amazonaws.com/Prod',
    }
    try:
        response = client.get(urls[package_id], follow_redirects=True, timeout=20)
        response.raise_for_status()
        if package_id == 'turn-up':
            # Exact GET and plain version response verified from the installed
            # TurnUpUpdaterUtils.GetLatestVersionNumber/GetAsync implementation.
            latest = response.text.strip()
            if not re.fullmatch(r'\d+(?:\.\d+)+', latest):
                raise ValueError('Turn Up version endpoint returned an unexpected response.')
            return compare_release(package_id, installed_version, latest, urls[package_id])
        if package_id == 'minidsp-device-console':
            data = yaml.safe_load(response.text)
            latest = data.get('version') if isinstance(data, dict) else None
            if not isinstance(latest, str) or _version(latest) is None:
                raise ValueError('miniDSP software feed has no comparable release version.')
            return compare_release(package_id, installed_version, latest, urls[package_id])
        if package_id == 'dirac-live':
            versions = set(re.findall(r'https://artifacts\.connect\.dirac\.com/public/accord/release/win64/diraclive-v(\d+(?:\.\d+)+)-setup\.exe', response.text))
            if len(versions) != 1:
                raise ValueError('Dirac Live Windows release link is missing or ambiguous.')
            return compare_release(package_id, installed_version, versions.pop(), urls[package_id])
        if package_id == 'nvidia-app-11-0-5-420':
            versions = set(re.findall(r'https://us\.download\.nvidia\.com/nvapp/client/(\d+(?:\.\d+){3})/NVIDIA_app_v\1\.exe', response.text))
            if len(versions) != 1:
                raise ValueError('NVIDIA App download release is missing or ambiguous.')
            return compare_release(package_id, installed_version, versions.pop(), urls[package_id])
        if package_id == 'peace':
            versions = re.findall(r'Version\s+(\d+(?:\.\d+){3})', response.text)
            if not versions:
                raise ValueError('Peace release version is missing.')
            # This project publishes its current release notes first, followed
            # by older notes. Reject a reordered or ambiguous historical page.
            latest = versions[0]
            if any(_version(version) > _version(latest) for version in versions):
                raise ValueError('Peace release notes are not ordered newest first.')
            return compare_release(package_id, installed_version, latest, urls[package_id])
        if package_id == 'equalizer-apo':
            data = response.json()['release']
            match = re.fullmatch(r'/([0-9.]+)/EqualizerAPO-x64-\1\.exe', data['filename'])
            if not match:
                raise ValueError('Unexpected Equalizer APO release identity/architecture.')
            url = f'https://sourceforge.net/projects/equalizerapo/files{data["filename"]}/download'
            if data['url'] != url:
                raise ValueError('Unexpected release URL.')
            result = compare_release(package_id, installed_version, match[1], url)
            checksum = data.get('sha256sum')
            if isinstance(checksum, str) and re.fullmatch(r'[a-f0-9]{64}', checksum):
                from dataclasses import replace
                result = replace(result, installer_url=url, installer_sha256=checksum)
            return result
        versions = set(re.findall(r'Voicemeeter\s+(2\.\d+\.\d+\.\d+)', response.text))
        if len(versions) != 1:
            raise ValueError('Banana release version is missing or ambiguous.')
        return compare_release(package_id, installed_version, versions.pop(), urls[package_id])
    except (httpx.HTTPError, ValueError, TypeError, KeyError, yaml.YAMLError) as exc:
        return VendorReleaseCheck(package_id, 'unknown', installed_version, release_url=urls.get(package_id), reason=str(exc))


def check_github_release(package_id: str, installed_version: str | None, client: httpx.Client) -> VendorReleaseCheck:
    repository = GITHUB_FEEDS[package_id]
    try:
        response = client.get(
            f'https://api.github.com/repos/{repository}/releases/latest',
            headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'sysync'},
            timeout=20,
        )
        response.raise_for_status()
        release = response.json()
        if not isinstance(release, dict) or release.get('draft') or release.get('prerelease'):
            raise ValueError('feed did not return a stable published release')
        latest = release.get('tag_name')
        url = release.get('html_url')
        if not isinstance(latest, str) or not isinstance(url, str) or not url.startswith(f'https://github.com/{repository}/releases/tag/'):
            raise ValueError('invalid release identity')
        current_parts = _version(installed_version) if installed_version else None
        latest_parts = _version(latest)
        status = 'unknown'
        reason = 'Installed or release version cannot be compared.'
        if current_parts is not None and latest_parts is not None:
            if current_parts < latest_parts:
                status, reason = 'update_available', None
            elif current_parts == latest_parts:
                status, reason = 'current', None
            else:
                reason = 'Installed build is newer than this feed; verify channel and product identity.'
        asset_name = {
            'RustDesk.RustDesk': f'rustdesk-{latest}-x86_64.exe',
            'w3champions': f'W3Champions_{latest}_x64_en-US.msi',
        }.get(package_id)
        assets = release.get('assets', [])
        matches = [asset for asset in assets if isinstance(asset, dict) and asset.get('name') == asset_name] if isinstance(assets, list) and asset_name else []
        installer_url = installer_sha256 = None
        if len(matches) == 1:
            asset = matches[0]
            download = asset.get('browser_download_url')
            digest = asset.get('digest')
            expected = f'https://github.com/{repository}/releases/download/{latest}/{asset_name}'
            if download == expected and isinstance(digest, str) and re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
                installer_url, installer_sha256 = download, digest.removeprefix('sha256:')
        return VendorReleaseCheck(package_id, status, installed_version, latest, url, reason, installer_url, installer_sha256)
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        return VendorReleaseCheck(package_id, 'unknown', installed_version, reason=str(exc))
