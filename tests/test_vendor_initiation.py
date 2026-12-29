from dataclasses import replace
import hashlib
from types import SimpleNamespace

import httpx
import pytest

from sysync.vendor_initiation import initiate_vendor_update
from sysync.vendor_releases import VendorReleaseCheck


def example():
    return VendorReleaseCheck('w3champions', 'update_available', '1.6.7', '1.6.14',
        installer_url='https://github.com/w3champions/launcher-e-release/releases/download/1.6.14/W3Champions_1.6.14_x64_en-US.msi',
        installer_sha256=hashlib.sha256(b'installer').hexdigest())


def test_without_approval_nothing_downloads_or_launches(tmp_path):
    def forbidden(*args):
        pytest.fail('No network or process permitted without approval')
    with httpx.Client(transport=httpx.MockTransport(forbidden)) as client:
        with pytest.raises(ValueError, match='approval'):
            initiate_vendor_update(example(), tmp_path, client, launch=forbidden)
    assert list(tmp_path.iterdir()) == []


def test_hash_failure_never_starts_installer(tmp_path):
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b'wrong'))) as client:
        with pytest.raises(ValueError, match='checksum'):
            initiate_vendor_update(example(), tmp_path, client, approved=True,
                launch=lambda command: pytest.fail('must not launch mismatched installer'))


def test_selected_verified_interactive_installer_is_only_initiated(tmp_path):
    commands = []
    def launch(command):
        commands.append(command)
        return SimpleNamespace(pid=123)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b'installer'))) as client:
        result = initiate_vendor_update(example(), tmp_path, client, approved=True, launch=launch)
    assert result['status'] == 'initiated'
    assert commands == [['msiexec.exe', '/i', str(tmp_path / 'W3Champions_1.6.14_x64_en-US.msi'), '/norestart']]


def test_foreign_asset_rejected_before_download(tmp_path):
    with httpx.Client() as client:
        with pytest.raises(ValueError, match='identity'):
            initiate_vendor_update(replace(example(), installer_url='https://example.com/installer.msi'), tmp_path, client, approved=True)


def test_equalizer_verifies_installer_and_backs_up_configuration_before_interactive_launch(tmp_path):
    config = tmp_path / 'config'
    config.mkdir()
    (config / 'config.txt').write_text('Include: peace.txt')
    check = VendorReleaseCheck('equalizer-apo', 'update_available', '1.3', '1.4.2',
        installer_url='https://sourceforge.net/projects/equalizerapo/files/1.4.2/EqualizerAPO-x64-1.4.2.exe/download',
        installer_sha256=hashlib.sha256(b'installer').hexdigest())
    def launch(command):
        backups = list((tmp_path / 'installers').glob('equalizer-config-backup-*'))
        assert len(backups) == 1
        assert (backups[0] / 'config.txt').read_text() == 'Include: peace.txt'
        assert command == [str(tmp_path / 'installers/EqualizerAPO-x64-1.4.2.exe')]
        return SimpleNamespace(pid=123)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b'installer'))) as client:
        result = initiate_vendor_update(check, tmp_path / 'installers', client, approved=True, config_reader=lambda: config, launch=launch)
    assert result['status'] == 'initiated'
    assert result['configuration_backup']


def test_wrong_architecture_rejected_before_download(tmp_path, monkeypatch):
    monkeypatch.setattr('sysync.vendor_initiation.platform.machine', lambda: 'ARM64')
    with httpx.Client(transport=httpx.MockTransport(lambda request: pytest.fail('No download'))) as client:
        with pytest.raises(ValueError, match='x64'):
            initiate_vendor_update(example(), tmp_path, client, approved=True)
