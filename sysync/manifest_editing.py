from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


SOURCE_ORDER = ('manual', 'chrome', 'script', 'url', 'cask', 'brew', 'winget', 'msstore', 'msix', 'steam', 'battlenet', 'ea', 'chocolatey', 'msys2', 'pipx', 'npm', 'mas', 'rippling')


@dataclass(frozen=True)
class PackageDescriptor:
    source: str | None
    channel: str | None = None
    app_id: int | None = None
    url: str | None = None
    display_name: str | None = None
    path: str | None = None
    package_name: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {}
        if self.source is not None:
            payload['source'] = self.source
        if self.channel is not None:
            payload['channel'] = self.channel
        if self.app_id is not None:
            payload['app_id'] = self.app_id
        if self.url is not None:
            payload['url'] = self.url
        if self.display_name is not None:
            payload['display_name'] = self.display_name
        if self.path is not None:
            payload['path'] = self.path
        if self.package_name is not None:
            payload['package_name'] = self.package_name
        return payload


@dataclass(frozen=True)
class ResolutionCandidate:
    package_id: str
    state: str
    manifest: PackageDescriptor
    detected: PackageDescriptor
    target: PackageDescriptor
    supports_machine_resolution: bool = False
    supports_uninstall: bool = False
    display_name: str | None = None
    description: str | None = None
    reason: str | None = None
    doc_url: str | None = None
    changelog_url: str | None = None
    skip_reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            'package_id': self.package_id,
            'state': self.state,
            'manifest': self.manifest.to_dict(),
            'detected': self.detected.to_dict(),
            'target': self.target.to_dict(),
            'supports_machine_resolution': self.supports_machine_resolution,
            'supports_uninstall': self.supports_uninstall,
            'display_name': self.display_name,
            'description': self.description,
            'reason': self.reason,
            'doc_url': self.doc_url,
            'changelog_url': self.changelog_url,
        }
        if self.skip_reason is not None:
            payload['skip_reason'] = self.skip_reason
        return payload


class MachineManifestEditor:
    def __init__(self, *, machine_manifest_path: Path, metadata_path: Path) -> None:
        self._machine_manifest_path = machine_manifest_path
        self._metadata_path = metadata_path

    def add_candidate(self, candidate: ResolutionCandidate, *, manifest_source: str | None = None) -> None:
        target_source = manifest_source or _manifest_source_name(candidate.target)
        if target_source is None:
            raise ValueError(f'Cannot add "{candidate.package_id}" without a target source')
        manifest = yaml.safe_load(self._machine_manifest_path.read_text(encoding='utf-8')) or {}
        manifest = _add_package_to_manifest(manifest, target_source=target_source, package_id=(candidate.target.package_name or candidate.package_id) if target_source == 'npm' else candidate.package_id)
        self._machine_manifest_path.write_text(_dump_yaml(_ordered_manifest(manifest)), encoding='utf-8')

        if target_source == 'mas' and candidate.target.app_id is not None:
            self._ensure_mas_metadata(candidate)

    def move_candidate(self, candidate: ResolutionCandidate, *, manifest_source: str | None = None) -> None:
        current_source = _manifest_source_name(candidate.manifest)
        if current_source is None:
            raise ValueError(f'Cannot move manifest entry for "{candidate.package_id}" without a current_manifest_source')
        target_source = manifest_source or _manifest_source_name(candidate.target)
        if target_source is None:
            raise ValueError(f'Cannot move "{candidate.package_id}" without a target source')
        manifest = yaml.safe_load(self._machine_manifest_path.read_text(encoding='utf-8')) or {}
        manifest = _remove_package_from_manifest(
            manifest,
            source=current_source,
            package_id=candidate.package_id,
        )
        manifest = _add_package_to_manifest(manifest, target_source=target_source, package_id=(candidate.target.package_name or candidate.package_id) if target_source == 'npm' else candidate.package_id)
        self._machine_manifest_path.write_text(_dump_yaml(_ordered_manifest(manifest)), encoding='utf-8')

        if target_source == 'mas' and candidate.target.app_id is not None:
            self._ensure_mas_metadata(candidate)

    def remove_candidate(self, candidate: ResolutionCandidate) -> None:
        # DesiredPackage uses source=brew + channel=cask; the yaml key is `cask:`.
        source = _manifest_source_name(candidate.manifest)
        if source is None:
            raise ValueError(f'Cannot undeclare "{candidate.package_id}" without a manifest source')
        manifest = yaml.safe_load(self._machine_manifest_path.read_text(encoding='utf-8')) or {}
        manifest = _remove_package_from_manifest(
            manifest,
            source=source,
            package_id=candidate.package_id,
        )
        self._machine_manifest_path.write_text(_dump_yaml(_ordered_manifest(manifest)), encoding='utf-8')

    def set_owner(self, package_id: str, owner_id: str) -> None:
        metadata = yaml.safe_load(self._metadata_path.read_text(encoding='utf-8')) or {}
        current = dict(metadata.get(package_id, {}))
        current['managed_by'] = owner_id
        metadata[package_id] = current
        self._metadata_path.write_text(_dump_yaml(metadata), encoding='utf-8')

    def _ensure_mas_metadata(self, candidate: ResolutionCandidate) -> None:
        metadata = yaml.safe_load(self._metadata_path.read_text(encoding='utf-8')) or {}
        current = dict(metadata.get(candidate.package_id, {}))
        current['app_id'] = candidate.target.app_id
        if candidate.display_name or candidate.target.display_name:
            current.setdefault('name', candidate.display_name or candidate.target.display_name)
        metadata[candidate.package_id] = current
        self._metadata_path.write_text(_dump_yaml(metadata), encoding='utf-8')


UndeclaredCandidate = ResolutionCandidate


def _manifest_source_name(descriptor: PackageDescriptor) -> str | None:
    if descriptor.source == 'brew' and descriptor.channel == 'cask':
        return 'cask'
    return descriptor.source


def _add_package_to_manifest(manifest: dict[str, Any], *, target_source: str, package_id: str) -> dict[str, Any]:
    packages = list(manifest.get(target_source, []))
    if package_id not in packages:
        packages.append(package_id)
        manifest[target_source] = sorted(packages)
    return manifest


def _remove_package_from_manifest(manifest: dict[str, Any], *, source: str, package_id: str) -> dict[str, Any]:
    packages = [package for package in manifest.get(source, []) if package != package_id]
    manifest[source] = packages
    return manifest


def _ordered_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    ordered: dict[str, Any] = {}
    for key in SOURCE_ORDER:
        if key in manifest:
            ordered[key] = manifest[key]
    for key, value in manifest.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def _dump_yaml(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, sort_keys=False, default_flow_style=False)
