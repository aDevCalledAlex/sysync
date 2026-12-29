import json
import subprocess

import pytest
from typer.testing import CliRunner

from sysync import cli, native_updaters
from sysync.package_state import build_report, load_machine_manifest
from sysync.sources.nvidia import DRIVER_ID, NvidiaSource
from sysync.sources.registry import discovery_sources


class DriverRunner:
    def __init__(self, version):
        self.version = version

    def run(self, command):
        rows = [] if self.version is None else [{'DisplayName': f'NVIDIA Graphics Driver {self.version}', 'DisplayVersion': self.version}]
        return subprocess.CompletedProcess(command, 0, json.dumps(rows), '')


@pytest.mark.parametrize('version', ['591.86', '617.42', None])
def test_stable_driver_identity_survives_upgrade_and_detects_absence(tmp_path, version):
    manifest = tmp_path / 'programs.yaml'
    manifest.write_text(f'nvidia: [{DRIVER_ID}]\n')
    desired = load_machine_manifest(manifest, {}, platform='windows')
    records = NvidiaSource().discover(DriverRunner(version), platform='windows')
    report = build_report(desired, records, metadata={}, platform='windows')
    assert report['items'][0]['state'] == ('correct' if version else 'missing')
    if version:
        assert records[0]['id'] == DRIVER_ID
        assert records[0]['version'] == version
    assert NvidiaSource().build_install_action(desired[DRIVER_ID]) is None


def test_source_only_discovers_on_windows():
    assert any(s.manifest_source == 'nvidia' for s in discovery_sources(platform='windows'))
    assert not any(s.manifest_source == 'nvidia' for s in discovery_sources(platform='mac'))
    assert NvidiaSource().discover(DriverRunner('617.42'), platform='mac') == []
    with pytest.raises(ValueError, match='Unsupported NVIDIA package'):
        NvidiaSource().load_desired('unknown', None, platform='windows')


@pytest.mark.parametrize('approve', [False, True])
def test_driver_handoff_never_claims_update_completion(tmp_path, monkeypatch, approve):
    (tmp_path / 'config/windows').mkdir(parents=True)
    (tmp_path / 'config/windows/programs.yaml').write_text(f'nvidia: [{DRIVER_ID}]\n')
    path = tmp_path / 'NVIDIA App.exe'
    path.touch()
    monkeypatch.setattr(cli.sys, 'platform', 'win32')
    monkeypatch.setattr(cli, 'sysync_config_root', lambda: tmp_path)
    monkeypatch.setattr(NvidiaSource, 'discover', lambda *args, **kwargs: [{'version': '617.42'}])
    monkeypatch.setattr(native_updaters, 'native_updater', lambda _: (path, 'NVIDIA Corporation'))
    calls = []
    def launch(package_id, *, approved):
        calls.append((package_id, approved))
        return {'status': 'client_opened'}
    monkeypatch.setattr(native_updaters, 'launch_native_updater', launch)
    result = CliRunner().invoke(cli.app, ['nvidia-updater'] + (['--approve'] if approve else []))
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload['status'] == ('client_opened' if approve else 'handoff_plan')
    assert payload['update_status'] == 'unknown'
    assert payload['latest_version'] is None
    assert calls == ([(DRIVER_ID, True)] if approve else [])
