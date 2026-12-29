from __future__ import annotations

import json
from typing import Any

from sysync.package_model import DesiredPackage, PackageMetadata
from sysync.sources.base import CommandRunnerProtocol, PackageSource


DRIVER_ID = 'nvidia-graphics-driver'
DRIVER_URL = 'https://www.nvidia.com/en-us/drivers/'
DRIVER_QUERY = (
    "$roots=@('HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
    "'HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'); "
    "@(Get-ItemProperty $roots -ErrorAction SilentlyContinue | "
    "Where-Object {$_.DisplayName -match '^NVIDIA Graphics Driver \\d' -and $_.Publisher -eq 'NVIDIA Corporation'} | "
    "Select-Object DisplayName,DisplayVersion) | ConvertTo-Json -Compress"
)


class NvidiaSource(PackageSource):
    """NVIDIA driver inventory with a separate assisted vendor handoff."""

    manifest_source = 'nvidia'
    kind = 'managed'

    def supports_platform(self, platform: str) -> bool:
        return platform == 'windows'

    def load_desired(self, package_id: str, meta: PackageMetadata | None, *, platform: str) -> DesiredPackage:
        if package_id != DRIVER_ID:
            raise ValueError(f'Unsupported NVIDIA package: {package_id}')
        return DesiredPackage(
            id=package_id, normalized_id=package_id, source=self.manifest_source,
            aliases=(package_id,),
            skip_reason=None if self.supports_platform(platform) else 'NVIDIA driver source supports Windows only',
        )

    def discover(self, runner: CommandRunnerProtocol, *, platform: str) -> list[dict[str, Any]]:
        if not self.supports_platform(platform):
            return []
        result = runner.run(['powershell.exe', '-NoProfile', '-Command', DRIVER_QUERY])
        rows = json.loads(result.stdout or '[]') or []
        if isinstance(rows, dict):
            rows = [rows]
        return [
            {'id': DRIVER_ID, 'source': self.manifest_source, 'name': row['DisplayName'], 'version': row['DisplayVersion']}
            for row in rows if row.get('DisplayVersion')
        ]

    def record_matches(self, record: dict[str, Any], package: DesiredPackage) -> bool:
        return record.get('source') == self.manifest_source and record.get('id') == package.normalized_id
