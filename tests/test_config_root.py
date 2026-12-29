from __future__ import annotations

from pathlib import Path
import sys

import pytest


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.config_root import ConfigRootError, default_env_file_path, load_config_root


def test_load_config_root_prefers_the_environment_variable_over_the_file(tmp_path: Path) -> None:
    config_dir = tmp_path / 'config'
    config_dir.mkdir()

    result = load_config_root(project_root=tmp_path, env={'SYSYNC_CONFIG_ROOT': str(config_dir)})

    assert result == config_dir


def test_load_config_root_reads_the_env_file_when_no_env_var_is_set(tmp_path: Path) -> None:
    config_dir = tmp_path / 'config'
    config_dir.mkdir()
    env_file = default_env_file_path(tmp_path)
    env_file.write_text(f'SYSYNC_CONFIG_ROOT={config_dir}\n', encoding='utf-8')

    result = load_config_root(project_root=tmp_path, env={})

    assert result == config_dir


def test_load_config_root_resolves_relative_paths_against_the_env_files_directory(tmp_path: Path) -> None:
    project_root = tmp_path / 'projects' / 'sysync'
    project_root.mkdir(parents=True)
    config_dir = tmp_path / 'config' / 'setup'
    config_dir.mkdir(parents=True)
    env_file = default_env_file_path(project_root)
    env_file.write_text('SYSYNC_CONFIG_ROOT=../../config/setup\n', encoding='utf-8')

    result = load_config_root(project_root=project_root, env={})

    assert result == config_dir


def test_load_config_root_ignores_comments_and_blank_lines(tmp_path: Path) -> None:
    config_dir = tmp_path / 'config'
    config_dir.mkdir()
    env_file = default_env_file_path(tmp_path)
    env_file.write_text(f'\n# a comment\nSYSYNC_CONFIG_ROOT={config_dir}\n', encoding='utf-8')

    result = load_config_root(project_root=tmp_path, env={})

    assert result == config_dir


def test_load_config_root_raises_a_clear_error_when_no_env_var_or_file_exists(tmp_path: Path) -> None:
    with pytest.raises(ConfigRootError, match='SYSYNC_CONFIG_ROOT'):
        load_config_root(project_root=tmp_path, env={})


def test_load_config_root_raises_when_env_file_omits_the_variable(tmp_path: Path) -> None:
    env_file = default_env_file_path(tmp_path)
    env_file.write_text('SOME_OTHER_VAR=1\n', encoding='utf-8')

    with pytest.raises(ConfigRootError, match='does not define'):
        load_config_root(project_root=tmp_path, env={})


def test_load_config_root_raises_when_the_resolved_path_is_not_a_directory(tmp_path: Path) -> None:
    with pytest.raises(ConfigRootError, match='not a directory'):
        load_config_root(project_root=tmp_path, env={'SYSYNC_CONFIG_ROOT': str(tmp_path / 'missing')})
