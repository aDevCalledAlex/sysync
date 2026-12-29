from __future__ import annotations

from typing import Callable, Protocol


class ReconcilerProtocol(Protocol):
    def status(self) -> dict[str, object]: ...
    def sync(self) -> int: ...
    def verify(self) -> dict[str, object]: ...
    def update_status(self) -> dict[str, object]: ...
    def update(self) -> int: ...


class ReporterProtocol(Protocol):
    def start(self, *, dry_run: bool, mode: str) -> None: ...
    def path_warning(self) -> None: ...
    def initial_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None: ...
    def final_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None: ...


def orchestrate_sync(
    *,
    dry_run: bool,
    path_install_results: list[dict[str, object]],
    reconcilers: dict[str, ReconcilerProtocol],
    reporter: ReporterProtocol,
    on_status: Callable[[dict[str, dict[str, object]]], None] | None = None,
) -> int:
    reporter.start(dry_run=dry_run, mode='sync')
    if any(result.get('status') == 'collision' for result in path_install_results):
        reporter.path_warning()

    domain_statuses = {name: rec.status() for name, rec in reconcilers.items()}
    if on_status is not None:
        on_status(domain_statuses)
    reporter.initial_status(domain_statuses=domain_statuses)

    if dry_run:
        return 1 if any(bool(s.get('has_drift')) for s in domain_statuses.values()) else 0

    for name, rec in reconcilers.items():
        if domain_statuses[name].get('has_drift'):
            exit_code = rec.sync()
            if exit_code != 0:
                return exit_code

    final_statuses = {name: rec.verify() for name, rec in reconcilers.items()}
    reporter.final_status(domain_statuses=final_statuses)
    return 1 if any(bool(s.get('has_drift')) for s in final_statuses.values()) else 0


def orchestrate_update(
    *,
    dry_run: bool,
    path_install_results: list[dict[str, object]],
    package_reconciler: ReconcilerProtocol,
    reporter: ReporterProtocol,
) -> int:
    reporter.start(dry_run=dry_run, mode='update')
    if any(result.get('status') == 'collision' for result in path_install_results):
        reporter.path_warning()

    package_status = package_reconciler.update_status()
    reporter.initial_status(domain_statuses={'packages': package_status, 'configure': {'has_drift': False, 'tasks': []}})

    if dry_run:
        return 1 if package_status.get('has_drift') else 0

    return package_reconciler.update()
