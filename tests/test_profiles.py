from __future__ import annotations

from pathlib import Path
import sys

import pytest


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.configure_manifest import default_configure_manifest_path
from sysync.package_state import default_paths
from sysync.profiles import available_profiles, detect_default_profile_name, get_profile


def test_available_profiles_expose_expected_profile_names() -> None:
    config_root = Path('/Users/alex/workspace/config/setup')

    profiles = available_profiles(config_root)

    assert set(profiles) == {'mac', 'windows', 'android-termux'}
    assert profiles['mac'].platform == 'mac'
    assert profiles['windows'].platform == 'windows'
    assert profiles['android-termux'].platform == 'android-termux'


def test_default_paths_and_configure_manifest_path_follow_selected_profile() -> None:
    config_root = Path('/Users/alex/workspace/config/setup')

    mac_paths = default_paths(config_root, profile_name='mac')
    windows_paths = default_paths(config_root, profile_name='windows')

    assert mac_paths.machine_manifest == config_root / 'config/mac/programs.yaml'
    assert default_configure_manifest_path(config_root, profile_name='mac') == config_root / 'config/mac/configure.yaml'
    assert windows_paths.machine_manifest == config_root / 'config/windows/programs.yaml'
    assert default_configure_manifest_path(config_root, profile_name='windows') == config_root / 'config/windows/configure.yaml'


@pytest.mark.parametrize(
    ('system', 'env', 'expected'),
    [
        ('Darwin', {}, 'mac'),
        ('Windows', {}, 'windows'),
        ('Linux', {'TERMUX_VERSION': '0.119.0'}, 'android-termux'),
        ('Linux', {'PREFIX': '/data/data/com.termux/files/usr'}, 'android-termux'),
    ],
)
def test_detect_default_profile_name_uses_platform_and_termux_signals(
    system: str,
    env: dict[str, str],
    expected: str,
) -> None:
    assert detect_default_profile_name(system=system, env=env) == expected


def test_detect_default_profile_name_rejects_ambiguous_linux() -> None:
    with pytest.raises(ValueError, match='Pass --profile explicitly'):
        detect_default_profile_name(system='Linux', env={})


def test_get_profile_rejects_unknown_name() -> None:
    config_root = Path('/Users/alex/workspace/config/setup')

    with pytest.raises(ValueError, match='Unknown setup profile'):
        get_profile(config_root, 'steam-deck')
