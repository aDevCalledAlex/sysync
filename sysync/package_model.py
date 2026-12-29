from __future__ import annotations

from dataclasses import dataclass
import re


def slugify(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r'[^a-z0-9]+', '-', value)
    return value.strip('-')


@dataclass(frozen=True)
class ScriptInstallStep:
    shell: str
    cmd: str
    platforms: tuple[str, ...]


@dataclass(frozen=True)
class UrlInstallStep:
    url: str
    platforms: tuple[str, ...]


@dataclass(frozen=True)
class PackageMetadata:
    package_id: str
    name: str | None = None
    app_id: int | None = None
    aliases: tuple[str, ...] = ()
    discovery_names: tuple[str, ...] = ()
    managed_by: str | None = None
    ignore_on: tuple[str, ...] = ()
    url: str | dict[str, str] | tuple[UrlInstallStep, ...] | None = None
    script: tuple[ScriptInstallStep, ...] = ()
    description: str | None = None
    reason: str | None = None
    doc_url: str | None = None
    changelog_url: str | None = None
    requires_manual_update: bool = False
    inventory_only_on: tuple[str, ...] = ()
    windows_inventory: dict[str, str] | None = None


@dataclass(frozen=True)
class DesiredPackage:
    id: str
    normalized_id: str
    source: str
    channel: str | None = None
    app_id: int | None = None
    install_url: str | None = None
    install_script_shell: str | None = None
    install_script_cmd: str | None = None
    aliases: tuple[str, ...] = ()
    skip_reason: str | None = None


@dataclass(frozen=True)
class PackageAction:
    kind: str
    source: str
    package_id: str
    channel: str | None = None
    app_id: int | None = None
    url: str | None = None
    shell: str | None = None
    cmd: str | None = None
    path: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            'kind': self.kind,
            'source': self.source,
            'package_id': self.package_id,
        }
        if self.channel is not None:
            payload['channel'] = self.channel
        if self.app_id is not None:
            payload['app_id'] = self.app_id
        if self.url is not None:
            payload['url'] = self.url
        if self.shell is not None:
            payload['shell'] = self.shell
        if self.cmd is not None:
            payload['cmd'] = self.cmd
        if self.path is not None:
            payload['path'] = self.path
        return payload
