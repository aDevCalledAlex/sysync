# Sysync

Declarative cross-platform machine sync control plane for packages, editor extensions, and host configuration.

## What it does

- **Package reconciliation** (`sysync/package_reconciler.py`, `sysync/sources/`): Compares declared manifests against live system state across package managers (Homebrew, npm/pnpm, uv, Cargo, Scoop/Winget, custom scripts) and surfaces drift, undeclared installs, and outdated versions.
- **Extension sync** (`sysync/extension_reconciler.py`): Tracks and reconciles IDE extensions from declarative manifests with cached VSIX support.
- **Host configuration** (`sysync/configure_reconciler.py`): Applies idempotent OS-level configuration tasks and tracks execution state in a local journal.
- **Review & journal** (`sysync/review.py`, `sysync/journal.py`, `sysync/update_log.py`): Produces structured diff snapshots and records every applied change so updates stay auditable and repeatable.

## Development

```sh
uv sync
uv run pytest
uv run sysync --help
```
