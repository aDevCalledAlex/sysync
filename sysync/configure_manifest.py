from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from sysync.profiles import SetupProfile, get_profile


class ConfigureManifestError(ValueError):
    pass


def default_configure_manifest_path(config_setup_root: Path, *, profile_name: str = 'mac') -> Path:
    return get_profile(config_setup_root, profile_name).configure_manifest


def configure_manifest_path_for_profile(profile: SetupProfile) -> Path:
    return profile.configure_manifest


def load_configure_manifest(path: Path) -> dict[str, dict[str, Any]]:
    raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    normalized = normalize_configure_manifest(raw)
    validate_no_cycles(normalized)
    return normalized


def normalize_configure_manifest(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict) or not raw:
        raise ConfigureManifestError('No tasks defined in input manifest')

    normalized: dict[str, dict[str, Any]] = {}
    task_names = set(raw)

    for task_name, spec in raw.items():
        task = dict(spec or {})
        if not any(key in task for key in ('checklist', 'run', 'deps')):
            raise ConfigureManifestError(
                f'Task "{task_name}" must have at least one property: checklist, run, or deps'
            )

        if 'checklist' in task:
            task['checklist'] = _normalize_checklist(task_name, task['checklist'])

        if 'run' in task:
            task['run'] = _normalize_command_block(task_name, 'run', task['run'])
            if 'verify' not in task:
                raise ConfigureManifestError(f'Task "{task_name}" has run but is missing required verify property')

        if 'verify' in task:
            if task['verify'] != 'always':
                task['verify'] = _normalize_command_block(task_name, 'verify', task['verify'])

        if 'deps' in task:
            task['deps'] = _normalize_string_or_array(task_name, 'deps', task['deps'])
            if task_name in task['deps']:
                raise ConfigureManifestError(f'Task "{task_name}" cannot depend on itself')
            for dep in task['deps']:
                if dep not in task_names:
                    raise ConfigureManifestError(f'Task "{task_name}" depends on non-existent task "{dep}"')

        normalized[task_name] = task

    return normalized


def validate_no_cycles(tasks: dict[str, dict[str, Any]]) -> None:
    visited: set[str] = set()
    stack: list[str] = []
    stack_set: set[str] = set()

    def dfs(task_name: str) -> None:
        if task_name in stack_set:
            cycle_start = stack.index(task_name)
            cycle = stack[cycle_start:] + [task_name]
            raise ConfigureManifestError(f'Circular dependency detected: {" → ".join(cycle)}')
        if task_name in visited:
            return

        visited.add(task_name)
        stack.append(task_name)
        stack_set.add(task_name)
        for dep in tasks[task_name].get('deps', []):
            dfs(dep)
        stack.pop()
        stack_set.remove(task_name)

    for task_name in tasks:
        dfs(task_name)


def _normalize_checklist(task_name: str, value: Any) -> list[Any] | dict[str, Any]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return value
    raise ConfigureManifestError(f'Task "{task_name}" has invalid checklist type')


def _normalize_string_or_array(task_name: str, field_name: str, value: Any) -> list[Any]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return value
    raise ConfigureManifestError(f'Task "{task_name}" has invalid {field_name} type')


def _normalize_command_block(task_name: str, field_name: str, value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        normalized: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ConfigureManifestError(f'Task "{task_name}" has invalid {field_name} type')
            normalized.append(item)
        return normalized
    if isinstance(value, dict):
        return [_normalize_command_spec(task_name, field_name, value)]
    raise ConfigureManifestError(f'Task "{task_name}" has invalid {field_name} type')


def _normalize_command_spec(task_name: str, field_name: str, value: dict[str, Any]) -> str:
    command = value.get('command')
    if not isinstance(command, str) or not command:
        raise ConfigureManifestError(f'Task "{task_name}" {field_name} is missing required command property')

    args = value.get('args', [])
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ConfigureManifestError(f'Task "{task_name}" has invalid {field_name} args type')

    # Preserve shell expressions like $solorepo in manifest-authored commands.
    return ' '.join([command, *args])
