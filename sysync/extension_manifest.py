from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import yaml


@dataclass(frozen=True)
class ExtensionEntry:
    id: str
    name: str | None = None
    version: str | None = None
    reason: str | None = None
    source: str | None = None
    description: str | None = None
    references: tuple[str, ...] = field(default_factory=tuple)
    changelog_url: str | None = None


@dataclass(frozen=True)
class ExtensionManifest:
    extensions: tuple[ExtensionEntry, ...]

    def by_id(self) -> dict[str, ExtensionEntry]:
        return {e.id.lower(): e for e in self.extensions}


class ExtensionManifestEditorProtocol(Protocol):
    def add_extension(self, extension_id: str, *, name: str | None = None) -> None: ...
    def remove_extension(self, extension_id: str) -> None: ...


class ExtensionManifestEditor:
    def __init__(self, manifest_path: Path) -> None:
        self._path = manifest_path

    def add_extension(self, extension_id: str, *, name: str | None = None) -> None:
        raw: dict[str, Any] = yaml.safe_load(self._path.read_text(encoding='utf-8')) or {} if self._path.exists() else {}
        extensions: list[dict[str, Any]] = list(raw.get('extensions', []))
        if any(e.get('id', '').lower() == extension_id.lower() for e in extensions):
            return
        entry: dict[str, Any] = {'id': extension_id}
        if name:
            entry['name'] = name
        extensions.append(entry)
        raw['extensions'] = extensions
        self._path.write_text(yaml.safe_dump(raw, sort_keys=False, default_flow_style=False), encoding='utf-8')

    def remove_extension(self, extension_id: str) -> None:
        if not self._path.exists():
            return
        raw: dict[str, Any] = yaml.safe_load(self._path.read_text(encoding='utf-8')) or {}
        extensions: list[dict[str, Any]] = list(raw.get('extensions', []))
        kept = [entry for entry in extensions if entry.get('id', '').lower() != extension_id.lower()]
        if len(kept) == len(extensions):
            return
        raw['extensions'] = kept
        self._path.write_text(yaml.safe_dump(raw, sort_keys=False, default_flow_style=False), encoding='utf-8')


def load_extension_manifest(path: Path) -> ExtensionManifest:
    if not path.exists():
        return ExtensionManifest(extensions=())
    raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    return ExtensionManifest(extensions=tuple(
        ExtensionEntry(
            id=item['id'],
            name=item.get('name'),
            version=str(item['version']) if item.get('version') is not None else None,
                reason=item.get('reason'),
            source=item.get('source'),
            description=item.get('description'),
            references=tuple(item.get('references', [])),
            changelog_url=item.get('changelog_url'),
        )
        for item in raw.get('extensions', [])
    ))
