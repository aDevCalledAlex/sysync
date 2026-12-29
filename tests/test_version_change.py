from sysync.version_change import parse_semver_core, version_change_level


def test_parse_semver_core_accepts_clean_versions() -> None:
    assert parse_semver_core('1.2.3') == (1, 2, 3)
    assert parse_semver_core('v14.0.0') == (14, 0, 0)
    assert parse_semver_core('4.75') == (4, 75, 0)
    assert parse_semver_core('1.2.3-beta.1') == (1, 2, 3)
    assert parse_semver_core('2.0.0+build.9') == (2, 0, 0)


def test_parse_semver_core_rejects_non_semver() -> None:
    assert parse_semver_core('') is None
    assert parse_semver_core('16.1,2026-05') is None
    assert parse_semver_core('15.1,2026-02') is None
    assert parse_semver_core('latest') is None
    assert parse_semver_core('1') is None
    assert parse_semver_core('2026.6.1') is None
    assert parse_semver_core('2026.7.0') is None


def test_version_change_level_classifies_major_minor_patch() -> None:
    assert version_change_level('13.0.0', '14.0.0') == 'major'
    assert version_change_level('4.74.1', '4.75.2') == 'minor'
    assert version_change_level('1.2.3', '1.2.4') == 'patch'
    assert version_change_level('1.2', '1.2.0') == '-'


def test_version_change_level_returns_hyphen_when_not_semver() -> None:
    assert version_change_level('16.1,2026-05', '16.2') == '-'
    assert version_change_level('16.1', '16.2,2026-05') == '-'
    assert version_change_level('abc', '1.0.0') == '-'
    assert version_change_level('2026.6.1', '2026.7.0') == '-'
