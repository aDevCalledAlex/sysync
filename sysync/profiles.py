from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import platform as py_platform


@dataclass(frozen=True)
class SetupProfile:
    name: str
    platform: str
    machine_manifest: Path
    configure_manifest: Path


def available_profiles(config_setup_root: Path) -> dict[str, SetupProfile]:
    config_root = config_setup_root / 'config'
    return {
        'mac': SetupProfile(
            name='mac',
            platform='mac',
            machine_manifest=config_root / 'mac/programs.yaml',
            configure_manifest=config_root / 'mac/configure.yaml',
        ),
        'windows': SetupProfile(
            name='windows',
            platform='windows',
            machine_manifest=config_root / 'windows/programs.yaml',
            configure_manifest=config_root / 'windows/configure.yaml',
        ),
        'android-termux': SetupProfile(
            name='android-termux',
            platform='android-termux',
            machine_manifest=config_root / 'android-termux/programs.yaml',
            configure_manifest=config_root / 'android-termux/configure.yaml',
        ),
    }


def get_profile(config_setup_root: Path, profile_name: str) -> SetupProfile:
    profiles = available_profiles(config_setup_root)
    if profile_name not in profiles:
        known = ', '.join(sorted(profiles))
        raise ValueError(f'Unknown setup profile "{profile_name}". Known profiles: {known}')
    return profiles[profile_name]


def detect_default_profile_name(
    *,
    system: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    detected_system = system or py_platform.system()
    environ = env or os.environ

    if detected_system == 'Darwin':
        return 'mac'
    if detected_system == 'Windows':
        return 'windows'
    if detected_system == 'Linux':
        if 'TERMUX_VERSION' in environ or environ.get('PREFIX') == '/data/data/com.termux/files/usr':
            return 'android-termux'
        raise ValueError('Could not infer a default setup profile for Linux. Pass --profile explicitly.')
    raise ValueError(f'Unsupported platform "{detected_system}". Pass --profile explicitly.')
