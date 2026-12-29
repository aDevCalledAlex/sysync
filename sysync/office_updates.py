"""Office channel-aware published-release check; no updater is executed."""
from __future__ import annotations

from html import unescape
import re

import httpx

from sysync.vendor_releases import VendorReleaseCheck, compare_release


CURRENT_CHANNEL_ID = '492350f6-3a01-4f97-b9c0-c7c6ddf67d60'
HISTORY_URL = 'https://learn.microsoft.com/en-us/officeupdates/update-history-microsoft365-apps-by-date'


def installed_office_channel() -> str | None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, 'SOFTWARE\\Microsoft\\Office\\ClickToRun\\Configuration',
                            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            value, _ = winreg.QueryValueEx(key, 'UpdateChannel')
            return value if isinstance(value, str) else None
    except OSError:
        return None


def check_office_release(installed: str | None, channel: str | None, client: httpx.Client) -> VendorReleaseCheck:
    package_id = 'microsoft-365-en-us'
    if channel not in {f'http://officecdn.microsoft.com/pr/{CURRENT_CHANNEL_ID}', f'https://officecdn.microsoft.com/pr/{CURRENT_CHANNEL_ID}'}:
        return VendorReleaseCheck(package_id, 'unknown', installed, reason='Installed Office channel is absent or not yet supported; do not compare against Current Channel.')
    try:
        response = client.get(HISTORY_URL, follow_redirects=True, timeout=20)
        response.raise_for_status()
        rows = re.findall(r'<tr\b[^>]*>(.*?)</tr>', response.text, re.S)
        builds = []
        for row in rows:
            cells = [unescape(re.sub(r'<[^>]*>', '', cell)).strip() for cell in re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.S)]
            if len(cells) == 6 and cells[0] == 'Current Channel' and re.fullmatch(r'\d+\.\d+', cells[2]):
                builds.append(cells[2])
        if len(builds) != 1:
            raise ValueError('Current Channel supported-build row is missing or ambiguous.')
        return compare_release(package_id, installed, f'16.0.{builds[0]}', HISTORY_URL)
    except (httpx.HTTPError, ValueError) as exc:
        return VendorReleaseCheck(package_id, 'unknown', installed, reason=str(exc))
