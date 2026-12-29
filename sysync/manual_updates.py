"""Windows manual-app update inventory, including unresolved owner-managed entries."""
from __future__ import annotations

from pathlib import Path
import subprocess
from typing import Callable

import httpx

from sysync.package_state import load_machine_manifest, load_package_metadata
from sysync.vendor_releases import GITHUB_FEEDS, check_github_release, check_audio_release
from sysync.office_updates import check_office_release, installed_office_channel
from sysync.native_updaters import native_updater


# Product-specific preferred mechanisms. These are decisions, not claims that
# the corresponding updater has a working unattended interface.
POLICIES = {
    'RustDesk.RustDesk': ('vendor_release', 'Official stable EXE release; preserve installed service and configuration.'),
    'w3champions': ('vendor_release', 'New launcher feed; use its signed native updater or selected installer.'),
    'a1111-web-ui-autoinstaller': ('vendor_release', 'Installer release only; WebUI checkout and extensions need separate checks.'),
    'qbittorrent': ('winget_candidate', 'Verify libtorrent variant before selecting one of the matching WinGet packages.'),
    'dirac-live': ('vendor_installer', 'Local maintenance check fails: no package sources. Compare official Dirac download release.'),
    'minidsp-device-console': ('vendor_updater', 'Check software through miniDSP; device firmware/template updates are separate.'),
    'equalizer-apo': ('vendor_installer', 'Official Equalizer APO release; preserve configuration and device bindings.'),
    'peace': ('vendor_updater', 'Peace release/setup; update independently of Equalizer APO.'),
    'turn-up': ('vendor_release', 'Installed updater HTTPS version endpoint; initiation disabled because its ZIP download uses HTTP without checksum verification.'),
    'voicemeeter-the-virtual-mixing-console': ('vendor_installer', 'Installed Banana edition; preserve edition and handle required reboot explicitly.'),
    'microsoft-365-en-us': ('native_updater', 'Office Click-to-Run; check build against the installed update channel.'),
    'nvidia-app-11-0-5-420': ('native_updater', 'NVIDIA App; separate app updates from graphics drivers and firmware.'),
    'razer-synapse': ('native_updater', 'Synapse 4 vendor updater; bootstrap installer version cannot be compared to app version.'),
    'razer-chroma': ('native_updater', 'Razer Chroma/App Engine; verify suite-level ownership of update actions.'),
    'redlauncher': ('owner_managed', 'Bundled launcher for installed Steam Cyberpunk 2077; use game/vendor servicing, not a standalone package update.'),
    'adobe-redeem-launcher': ('inventory_only', 'MSI redemption utility; no independent updater recommended.'),
    'intel-r-wireless-bluetooth-r': ('owner_managed', 'Hardware-applicable Intel Driver & Support Assistant or OEM update.'),
    'windows-subsystem-for-linux-update': ('owner_managed', 'Legacy kernel MSI is inventory-only; manage the active WSL package separately.'),
}

OWNERS = {
    'redlauncher': 'steam-1091500 / CD PROJEKT RED launcher servicing',
    'adobe-redeem-launcher': 'MSI OEM redemption utility (inventory only)',
    'intel-r-wireless-bluetooth-r': 'Applicable Intel/OEM hardware driver servicing',
    'windows-subsystem-for-linux-update': 'Microsoft.WSL',
    'asus-bluetooth-usb-adapter': 'ASUS/device driver servicing',
    'intel-r-computing-improvement-program': 'Intel suite',
    'microsoft-update-health-tools': 'Windows Update',
    'microsoft-visual-c-2008-redistributable-x86-9-0-30729-17': 'Dependent app / Visual C++ runtime servicing',
    'microsoft-windows-application-compatibility-fix-database': 'Originating compatibility installer (not yet identified)',
    'microsoft-windows-desktop-runtime-6-0-36-x86': 'Dependent app / x86 .NET runtime servicing',
    'minidsp-usb-audio-class2-driver-v5-57-0': 'miniDSP hardware driver package',
    'mozilla-maintenance-service': 'Mozilla.Firefox',
    'nordupdater': 'NordSecurity.NordVPN',
    'nordvpn-network-tap': 'NordSecurity.NordVPN',
    'npcap': 'Npcap official installer, coordinated with Wireshark/other consumers',
    'nvidia-frameview-sdk-1-5-11504-36206172': 'NVIDIA suite',
    'realtek-ethernet-controller-driver': 'OEM / Windows Update hardware driver servicing',
    'realtek-usb-audio': 'Device vendor audio driver servicing',
    'tp-link-bluetooth-driver': 'TP-Link hardware revision-specific driver servicing',
    'update-for-x64-based-windows-systems-kb5001716': 'Windows Update',
}


def installed_registry_version(native_id: str) -> str | None:
    """Read only the exact cataloged ARP registration, never a display-name match."""
    import winreg

    parts = native_id.split('\\', 3)
    if len(parts) != 4 or parts[0] != 'ARP' or parts[1] not in {'Machine', 'User'} or parts[2] not in {'X64', 'X86'}:
        return None
    hive = winreg.HKEY_LOCAL_MACHINE if parts[1] == 'Machine' else winreg.HKEY_CURRENT_USER
    view = winreg.KEY_WOW64_64KEY if parts[2] == 'X64' else winreg.KEY_WOW64_32KEY
    try:
        with winreg.OpenKey(hive, 'Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\' + parts[3], 0, winreg.KEY_READ | view) as key:
            value, _ = winreg.QueryValueEx(key, 'DisplayVersion')
            return value if isinstance(value, str) and value else None
    except OSError:
        return None


def manual_update_inventory(
    config_root: Path,
    client: httpx.Client,
    read_version: Callable[[str], str | None] = installed_registry_version,
) -> list[dict[str, object]]:
    metadata = load_package_metadata(config_root / 'package_metadata.yaml')
    desired = load_machine_manifest(config_root / 'config/windows/programs.yaml', metadata, platform='windows')
    rows: list[dict[str, object]] = []
    for package in desired.values():
        if package.source != 'manual':
            continue
        meta = metadata[package.id]
        native_id = (meta.windows_inventory or {}).get('native_id', '')
        installed = read_version(native_id)
        if installed is None and package.id == 'voicemeeter-the-virtual-mixing-console' and read_version is installed_registry_version:
            # Registry DisplayVersion is absent for this installation. Read the
            # verified Banana binary's version resource without starting it.
            result = subprocess.run(['powershell.exe', '-NoProfile', '-Command',
                "(Get-Item -LiteralPath 'C:\\Program Files (x86)\\VB\\Voicemeeter\\voicemeeterpro.exe').VersionInfo.ProductVersion"],
                capture_output=True, text=True, timeout=15)
            installed = result.stdout.strip().replace(', ', '.') or None
        mechanism, reason = POLICIES.get(package.id, ('unresolved', 'Identify owning installer before enabling update actions.'))
        row: dict[str, object] = {
            'package_id': package.id, 'name': meta.name, 'native_id': native_id,
            'installed_version': installed, 'status': 'unknown', 'mechanism': mechanism,
            'reason': reason, 'inventory_only': 'windows' in meta.inventory_only_on,
            'initiation_supported': False,
            'update_owner': OWNERS.get(package.id),
            'next_step': reason,
            'client_handoff_supported': bool(native_updater(package.id) and native_updater(package.id)[0].is_file()),
        }
        if package.id in OWNERS:
            row['mechanism'] = 'owner_managed'
            row['reason'] = f'Update through {OWNERS[package.id]}; no independent bulk installer action.'
            row['next_step'] = f'Check applicable updates through {OWNERS[package.id]}.'
        if row['inventory_only'] or row['mechanism'] in {'owner_managed', 'inventory_only'}:
            row['status'] = 'owner_managed'
        elif package.id in GITHUB_FEEDS:
            result = check_github_release(package.id, installed, client).to_dict()
            row.update(result)
            row['reason'] = result['reason'] or reason
            row['initiation_supported'] = bool(result['installer_url'] and result['installer_sha256'] and result['status'] == 'update_available')
        elif package.id in {'equalizer-apo', 'voicemeeter-the-virtual-mixing-console', 'peace', 'nvidia-app-11-0-5-420', 'dirac-live', 'minidsp-device-console', 'turn-up'}:
            result = check_audio_release(package.id, installed, client).to_dict()
            row.update(result)
            row['reason'] = result['reason'] or reason
            row['initiation_supported'] = bool(result['installer_url'] and result['installer_sha256'] and result['status'] == 'update_available')
        elif package.id == 'microsoft-365-en-us' and read_version is installed_registry_version:
            channel = installed_office_channel()
            result = check_office_release(installed, channel, client).to_dict()
            row.update(result)
            row['channel'] = channel
            row['availability_basis'] = 'published_channel_build'
            row['reason'] = result['reason'] or 'Published Current Channel baseline; rollout/policy may affect what the native updater offers.'
            row['next_step'] = 'Office app → File → Account → Update Options → Update Now. Native initiation/completion contract still unverified.'
        if package.id == 'turn-up':
            row['update_owner'] = 'TurnUpUpdater service'
            row['next_step'] = 'If a newer release appears, obtain a vendor HTTPS installer or verified update artifact before adding initiation; do not trigger the legacy HTTP ZIP updater.'
        rows.append(row)
    return rows
