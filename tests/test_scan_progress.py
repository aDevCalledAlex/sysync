from sysync.scan_progress import planned_discovery_scan_steps, planned_update_scan_steps


def test_planned_discovery_scan_steps_for_mac() -> None:
    steps = planned_discovery_scan_steps(platform='mac')
    ids = [step['id'] for step in steps]
    assert 'brew' in ids
    assert 'cask' in ids
    assert 'ios' in ids
    assert 'winget' not in ids


def test_planned_update_scan_steps_prefixes_detect_and_outdated() -> None:
    steps = planned_update_scan_steps(platform='mac')
    ids = [step['id'] for step in steps]
    assert 'detect:brew' in ids
    assert 'detect:cask' in ids
    assert 'outdated:brew' in ids
    assert 'outdated:ios' in ids
    assert 'outdated:winget' not in ids
    assert ids.index('detect:brew') < ids.index('outdated:brew')


def test_planned_update_scan_steps_for_windows_excludes_mac_sources() -> None:
    ids = [step['id'] for step in planned_update_scan_steps(platform='windows')]

    assert 'detect:winget' in ids
    assert 'outdated:winget' in ids
    assert 'detect:brew' not in ids
    assert 'outdated:brew' not in ids
    assert 'outdated:mas' not in ids
    assert 'outdated:ios' not in ids
