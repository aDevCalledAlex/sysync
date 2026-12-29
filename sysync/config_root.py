from __future__ import annotations

import os
from pathlib import Path


ENV_VAR = 'SYSYNC_CONFIG_ROOT'


class ConfigRootError(RuntimeError):
    pass


def default_env_file_path(project_root: Path) -> Path:
    return project_root / '.env'


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#') or '=' not in stripped:
            continue
        key, _, value = stripped.partition('=')
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_config_root(
    *,
    project_root: Path,
    env: dict[str, str] | None = None,
    env_file: Path | None = None,
) -> Path:
    """Resolve the directory holding sysync's managed config (profiles, manifests, decisions).

    Looked up from the `SYSYNC_CONFIG_ROOT` environment variable, falling back to an env file
    (default: `<project_root>/.env`) so sysync's code never hardcodes where a particular repo
    keeps its config -- that's data, supplied from outside the package.
    """
    environ = env if env is not None else os.environ
    path = env_file if env_file is not None else default_env_file_path(project_root)

    if ENV_VAR in environ:
        raw = environ[ENV_VAR]
        base = project_root
    else:
        if not path.exists():
            raise ConfigRootError(
                f'{ENV_VAR} is not set and no env file was found at {path}. '
                f'Create it (see {path.parent / ".env.example"}) with a line like '
                f'{ENV_VAR}=../../config/setup, or set the {ENV_VAR} environment variable directly.'
            )
        values = _parse_env_file(path)
        if ENV_VAR not in values:
            raise ConfigRootError(f'{path} does not define {ENV_VAR}.')
        raw = values[ENV_VAR]
        base = path.parent

    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (base / candidate).resolve()
    if not candidate.is_dir():
        raise ConfigRootError(f'{ENV_VAR} points at "{candidate}", which is not a directory.')
    return candidate
