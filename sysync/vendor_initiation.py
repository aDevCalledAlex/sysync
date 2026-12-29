"""Selected interactive update initiation; installer execution requires explicit approval."""
from __future__ import annotations

import hashlib
import platform
from pathlib import Path
import shutil
import subprocess
import uuid
from urllib.parse import urlparse

import httpx

from sysync.vendor_releases import GITHUB_FEEDS, VendorReleaseCheck


def equalizer_configuration() -> Path:
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, 'SOFTWARE\\EqualizerAPO', 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        value, _ = winreg.QueryValueEx(key, 'ConfigPath')
    if not isinstance(value, str) or not Path(value).is_dir():
        raise ValueError('Installed Equalizer APO configuration directory could not be verified.')
    return Path(value)


def initiate_vendor_update(
    check: VendorReleaseCheck,
    directory: Path,
    client: httpx.Client,
    *,
    approved: bool = False,
    launch=subprocess.Popen,
    config_reader=equalizer_configuration,
) -> dict[str, object]:
    if not approved:
        raise ValueError('Explicit approval is required before downloading or starting an installer.')
    if check.package_id not in {'RustDesk.RustDesk', 'w3champions', 'equalizer-apo'} or check.status != 'update_available':
        raise ValueError('No verified update initiation for this package/status.')
    if platform.machine().lower() not in {'amd64', 'x86_64'}:
        raise ValueError('These verified installers require an x64 Windows machine.')
    if not check.installer_url or not check.installer_sha256:
        raise ValueError('No verified installer asset and checksum.')
    filename = Path(urlparse(check.installer_url).path).name
    if check.package_id == 'equalizer-apo':
        expected_name = f'EqualizerAPO-x64-{check.latest_version}.exe'
        expected_url = f'https://sourceforge.net/projects/equalizerapo/files/{check.latest_version}/{expected_name}/download'
        filename = expected_name
    else:
        expected_name = f'rustdesk-{check.latest_version}-x86_64.exe' if check.package_id == 'RustDesk.RustDesk' else f'W3Champions_{check.latest_version}_x64_en-US.msi'
        expected_url = f'https://github.com/{GITHUB_FEEDS[check.package_id]}/releases/download/{check.latest_version}/{expected_name}'
    if filename != expected_name or check.installer_url != expected_url:
        raise ValueError('Unexpected vendor installer identity.')
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    # The caller supplies a task/application-owned directory. Reject an existing
    # symlink before writing; never execute an unverified prior download.
    if path.is_symlink():
        raise ValueError('Installer destination is a symlink.')
    digest = hashlib.sha256()
    with client.stream('GET', check.installer_url, follow_redirects=True, timeout=120) as response:
        response.raise_for_status()
        with path.open('wb') as target:
            for chunk in response.iter_bytes():
                target.write(chunk)
                digest.update(chunk)
    if digest.hexdigest() != check.installer_sha256:
        raise ValueError('Installer checksum mismatch; nothing was executed.')
    backup = None
    if check.package_id == 'equalizer-apo':
        backup = directory / f'equalizer-config-backup-{uuid.uuid4().hex[:12]}'
        shutil.copytree(config_reader(), backup, symlinks=True)
    # Keep the interaction visible. RustDesk's silent installer also installs a
    # printer driver, so it is deliberately not the default initiation command.
    command = ['msiexec.exe', '/i', str(path), '/norestart'] if path.suffix == '.msi' else [str(path)]
    process = launch(command)
    return {'package_id': check.package_id, 'status': 'initiated', 'pid': process.pid,
            'target_version': check.latest_version, 'installer': str(path),
            'configuration_backup': str(backup) if backup is not None else None,
            'reason': 'Interactive installer started; completion requires a subsequent installed-version check.'}
