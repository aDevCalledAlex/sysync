from __future__ import annotations

from pathlib import Path
import sys


SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.orchestrator import orchestrate_sync, orchestrate_update


class FakePackageReconciler:
    def __init__(self, *, drift_before: bool, drift_after: bool = False, exit_code: int = 0) -> None:
        self.drift_before = drift_before
        self.drift_after = drift_after
        self.exit_code = exit_code
        self.calls: list[dict[str, object]] = []

    def status(self) -> dict[str, object]:
        self.calls.append({'method': 'status'})
        return {'has_drift': self.drift_before}

    def sync(self) -> int:
        self.calls.append({'method': 'sync'})
        return self.exit_code

    def verify(self) -> dict[str, object]:
        self.calls.append({'method': 'verify'})
        return {'has_drift': self.drift_after}

    def update_status(self) -> dict[str, object]:
        self.calls.append({'method': 'update_status'})
        return {'has_drift': self.drift_before, 'actions': []}

    def update(self) -> int:
        self.calls.append({'method': 'update'})
        return self.exit_code


class FakeConfigReconciler:
    def __init__(self, *, drift_before: bool, drift_after: bool = False, exit_code: int = 0) -> None:
        self.drift_before = drift_before
        self.drift_after = drift_after
        self.exit_code = exit_code
        self.calls: list[dict[str, object]] = []

    def status(self) -> dict[str, object]:
        self.calls.append({'method': 'status'})
        return {'has_drift': self.drift_before}

    def sync(self) -> int:
        self.calls.append({'method': 'sync'})
        return self.exit_code

    def verify(self) -> dict[str, object]:
        self.calls.append({'method': 'verify'})
        return {'has_drift': self.drift_after}

    def update_status(self) -> dict[str, object]:
        self.calls.append({'method': 'update_status'})
        return {'has_drift': self.drift_before, 'actions': []}

    def update(self) -> int:
        self.calls.append({'method': 'update'})
        return self.exit_code


class FakeReporter:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    def start(self, *, dry_run: bool, mode: str) -> None:
        self.events.append({'event': 'start', 'dry_run': dry_run, 'mode': mode})

    def path_warning(self) -> None:
        self.events.append({'event': 'path_warning'})

    def initial_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None:
        self.events.append(
            {
                'event': 'initial_status',
                'package_drift': domain_statuses.get('packages', {}).get('has_drift', False),
                'config_drift': domain_statuses.get('configure', {}).get('has_drift', False),
            }
        )

    def final_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None:
        self.events.append(
            {
                'event': 'final_status',
                'package_drift': domain_statuses.get('packages', {}).get('has_drift', False),
                'config_drift': domain_statuses.get('configure', {}).get('has_drift', False),
            }
        )


def test_dry_run_is_detection_only() -> None:
    packages = FakePackageReconciler(drift_before=True)
    config = FakeConfigReconciler(drift_before=True)
    reporter = FakeReporter()

    exit_code = orchestrate_sync(
        dry_run=True,
        path_install_results=[{'status': 'unchanged'}],
        reconcilers={'packages': packages, 'configure': config},
        reporter=reporter,
    )

    assert exit_code == 1
    assert packages.calls == [{'method': 'status'}]
    assert config.calls == [{'method': 'status'}]
    assert reporter.events == [
        {'event': 'start', 'dry_run': True, 'mode': 'sync'},
        {'event': 'initial_status', 'package_drift': True, 'config_drift': True},
    ]


def test_apply_mode_runs_package_then_config_then_verify() -> None:
    packages = FakePackageReconciler(drift_before=True, drift_after=False)
    config = FakeConfigReconciler(drift_before=True, drift_after=False)
    reporter = FakeReporter()

    exit_code = orchestrate_sync(
        dry_run=False,
        path_install_results=[{'status': 'unchanged'}],
        reconcilers={'packages': packages, 'configure': config},
        reporter=reporter,
    )

    assert exit_code == 0
    assert packages.calls == [
        {'method': 'status'},
        {'method': 'sync'},
        {'method': 'verify'},
    ]
    assert config.calls == [
        {'method': 'status'},
        {'method': 'sync'},
        {'method': 'verify'},
    ]
    assert reporter.events == [
        {'event': 'start', 'dry_run': False, 'mode': 'sync'},
        {'event': 'initial_status', 'package_drift': True, 'config_drift': True},
        {'event': 'final_status', 'package_drift': False, 'config_drift': False},
    ]


def test_apply_mode_skips_sync_when_already_converged_but_still_verifies() -> None:
    packages = FakePackageReconciler(drift_before=False, drift_after=False)
    config = FakeConfigReconciler(drift_before=False, drift_after=False)
    reporter = FakeReporter()

    exit_code = orchestrate_sync(
        dry_run=False,
        path_install_results=[{'status': 'unchanged'}],
        reconcilers={'packages': packages, 'configure': config},
        reporter=reporter,
    )

    assert exit_code == 0
    assert packages.calls == [{'method': 'status'}, {'method': 'verify'}]
    assert config.calls == [{'method': 'status'}, {'method': 'verify'}]


def test_path_install_collision_warns_but_does_not_block_sync() -> None:
    packages = FakePackageReconciler(drift_before=False, drift_after=False)
    config = FakeConfigReconciler(drift_before=False, drift_after=False)
    reporter = FakeReporter()

    exit_code = orchestrate_sync(
        dry_run=False,
        path_install_results=[{'status': 'collision'}],
        reconcilers={'packages': packages, 'configure': config},
        reporter=reporter,
    )

    assert exit_code == 0
    assert reporter.events[1] == {'event': 'path_warning'}


def test_nonzero_when_drift_remains_after_apply() -> None:
    packages = FakePackageReconciler(drift_before=True, drift_after=True)
    config = FakeConfigReconciler(drift_before=False, drift_after=False)
    reporter = FakeReporter()

    exit_code = orchestrate_sync(
        dry_run=False,
        path_install_results=[{'status': 'unchanged'}],
        reconcilers={'packages': packages, 'configure': config},
        reporter=reporter,
    )

    assert exit_code == 1
    assert reporter.events[-1] == {'event': 'final_status', 'package_drift': True, 'config_drift': False}


def test_config_sync_does_not_run_if_package_sync_hard_fails() -> None:
    packages = FakePackageReconciler(drift_before=True, exit_code=2, drift_after=True)
    config = FakeConfigReconciler(drift_before=True, drift_after=True)
    reporter = FakeReporter()

    exit_code = orchestrate_sync(
        dry_run=False,
        path_install_results=[{'status': 'unchanged'}],
        reconcilers={'packages': packages, 'configure': config},
        reporter=reporter,
    )

    assert exit_code == 2
    assert packages.calls == [{'method': 'status'}, {'method': 'sync'}]
    assert config.calls == [{'method': 'status'}]


def test_update_dry_run_is_detection_only() -> None:
    packages = FakePackageReconciler(drift_before=True)
    reporter = FakeReporter()

    exit_code = orchestrate_update(
        dry_run=True,
        path_install_results=[{'status': 'unchanged'}],
        package_reconciler=packages,
        reporter=reporter,
    )

    assert exit_code == 1
    assert packages.calls == [{'method': 'update_status'}]
    assert reporter.events == [
        {'event': 'start', 'dry_run': True, 'mode': 'update'},
        {'event': 'initial_status', 'package_drift': True, 'config_drift': False},
    ]


def test_update_mode_runs_update_actions() -> None:
    packages = FakePackageReconciler(drift_before=True, exit_code=0)
    reporter = FakeReporter()

    exit_code = orchestrate_update(
        dry_run=False,
        path_install_results=[{'status': 'unchanged'}],
        package_reconciler=packages,
        reporter=reporter,
    )

    assert exit_code == 0
    assert packages.calls == [{'method': 'update_status'}, {'method': 'update'}]
    assert reporter.events == [
        {'event': 'start', 'dry_run': False, 'mode': 'update'},
        {'event': 'initial_status', 'package_drift': True, 'config_drift': False},
    ]
