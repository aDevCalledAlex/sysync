from __future__ import annotations

from pathlib import Path
import sys


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.manifest_editing import PackageDescriptor, UndeclaredCandidate
from sysync.undeclared_resolver import (
    action_text,
    available_manifest_sources,
    descriptor_label,
    resolution_label,
    resolution_summary,
)


def test_descriptor_label_includes_channel_for_casks() -> None:
    candidate = UndeclaredCandidate(
        package_id='tor-browser',
        state='undeclared',
        manifest=PackageDescriptor(source=None),
        detected=PackageDescriptor(source='brew', channel='cask'),
        target=PackageDescriptor(source='brew', channel='cask'),
    )

    assert descriptor_label(candidate.detected) == 'cask'


def test_resolution_label_includes_app_id_for_mas() -> None:
    candidate = UndeclaredCandidate(
        package_id='audible',
        state='undeclared',
        manifest=PackageDescriptor(source=None),
        detected=PackageDescriptor(source='mas', app_id=379693831),
        target=PackageDescriptor(source='mas', app_id=379693831),
    )

    assert resolution_label(candidate, 'manifest') == 'manifest mas id 379693831'


def test_available_manifest_sources_allows_mas_override_when_app_id_is_known() -> None:
    candidate = UndeclaredCandidate(
        package_id='cooklist',
        state='undeclared',
        manifest=PackageDescriptor(source=None),
        detected=PackageDescriptor(source='manual'),
        target=PackageDescriptor(source='manual', app_id=123456789),
    )

    assert available_manifest_sources(candidate) == ('manual', 'mas')


def test_action_text_uses_semantic_colors() -> None:
    assert str(action_text('manifest')) == 'manifest'
    assert action_text('manifest').style == 'bold #22c55e'
    assert action_text('machine').style == 'bold #38bdf8'
    assert action_text('skip').style == '#94a3b8'


def test_resolution_summary_counts_decisions() -> None:
    candidates = [
        UndeclaredCandidate(
            package_id='tor-browser',
            state='undeclared',
            manifest=PackageDescriptor(source=None),
            detected=PackageDescriptor(source='brew', channel='cask'),
            target=PackageDescriptor(source='brew', channel='cask'),
        ),
        UndeclaredCandidate(
            package_id='cooklist',
            state='undeclared',
            manifest=PackageDescriptor(source=None),
            detected=PackageDescriptor(source='manual'),
            target=PackageDescriptor(source='manual'),
        ),
        UndeclaredCandidate(
            package_id='audible',
            state='wrong_source',
            manifest=PackageDescriptor(source='mas', app_id=379693831),
            detected=PackageDescriptor(source='manual'),
            target=PackageDescriptor(source='manual'),
        ),
    ]

    assert resolution_summary(
        candidates,
        {
            'tor-browser': 'manifest',
            'cooklist': 'manifest',
            'audible': 'machine',
        },
    ) == 'Manifest<-Detected 2  Machine<-Manifest 1  Skip 0'
