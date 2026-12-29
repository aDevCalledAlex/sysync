"""Classify a version bump as major / minor / patch, or '-' when not clean semver."""

from __future__ import annotations

import re

_SEMVER_CORE = re.compile(
    r'^v?(?P<major>\d+)\.(?P<minor>\d+)(?:\.(?P<patch>\d+))?(?P<rest>.*)$'
)

# Calendar / marketing schemes like Bitwarden `2026.6.1` look like X.Y.Z but are not
# semver; treat four-digit (and larger) "majors" as non-semver.
_MIN_YEARLIKE_MAJOR = 1000


def parse_semver_core(version: str) -> tuple[int, int, int] | None:
    """Return (major, minor, patch) only when the string is clean semver-like.

    Accepts optional leading `v`, optional missing patch (treated as 0), and an
    optional prerelease/build suffix starting with `-` or `+`. Rejects brew-style
    comma dates and other trailing junk (`16.1,2026-05` → None), and year-like
    majors (`2026.6.1` → None).
    """
    text = version.strip()
    if not text:
        return None
    match = _SEMVER_CORE.match(text)
    if match is None:
        return None
    rest = match.group('rest')
    if rest and rest[0] not in {'-', '+'}:
        return None
    major = int(match.group('major'))
    if major >= _MIN_YEARLIKE_MAJOR:
        return None
    patch = match.group('patch')
    return (major, int(match.group('minor')), int(patch) if patch is not None else 0)


def version_change_level(current: str, latest: str) -> str:
    """Return 'major' | 'minor' | 'patch' | '-' for UI / agent triage."""
    left = parse_semver_core(current)
    right = parse_semver_core(latest)
    if left is None or right is None:
        return '-'
    if left[0] != right[0]:
        return 'major'
    if left[1] != right[1]:
        return 'minor'
    if left[2] != right[2]:
        return 'patch'
    return '-'
