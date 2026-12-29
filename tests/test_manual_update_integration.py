from types import SimpleNamespace

from sysync.package_model import DesiredPackage
from sysync.package_reconciler import PackageReconciler, OutdatedCheck, build_manual_update_candidates


def test_verified_manual_releases_join_pending_updates_without_unknowns_or_components(monkeypatch):
    from sysync import package_reconciler
    rows = [
        {'package_id': 'rust', 'status': 'update_available', 'installed_version': '1.0', 'latest_version': '1.1', 'initiation_supported': True},
        {'package_id': 'unknown', 'status': 'unknown', 'installed_version': '1.0'},
        {'package_id': 'component', 'status': 'update_available', 'installed_version': '1.0', 'latest_version': '1.1', 'inventory_only': True},
        {'package_id': 'current', 'status': 'current', 'installed_version': '1.1', 'latest_version': '1.1'},
    ]
    snapshot = {'desired_packages': {row['package_id']: DesiredPackage(id=row['package_id'], normalized_id=row['package_id'], source='manual') for row in rows}, 'report': {'items': []}}
    monkeypatch.setattr(package_reconciler, 'check_outdated_packages', lambda *args, **kwargs: OutdatedCheck({}))
    reconciler = PackageReconciler(detector=SimpleNamespace(current_state=lambda **kwargs: snapshot), manager=object(), platform='windows', manual_update_reader=lambda: rows)
    candidates = reconciler.pending_updates()
    assert [candidate.package_id for candidate in candidates] == ['rust']
    assert candidates[0].requires_manual_update
    assert 'manual-update --id rust' in candidates[0].reason
    assert 'Generic apply-updates skips' in candidates[0].reason
    assert {candidate.package_id for candidate in build_manual_update_candidates(snapshot, rows, include_current=True)} == {'rust', 'current'}
