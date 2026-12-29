import json
from types import SimpleNamespace

import pytest

from sysync import native_updaters


def test_unapproved_handoff_never_reads_signature_or_launches():
    def unexpected(*args, **kwargs):
        pytest.fail('Unapproved handoff performed an operation')
    with pytest.raises(ValueError, match='Explicit approval'):
        native_updaters.launch_native_updater('razer-synapse', run=unexpected, launch=unexpected)


@pytest.mark.parametrize(('status', 'subject', 'accepted'), [
    ('Valid', 'CN=Razer USA Ltd., O=Razer USA Ltd.', True),
    ('NotSigned', 'CN=Razer USA Ltd., O=Razer USA Ltd.', False),
    ('Valid', 'CN=Razer USA Ltd. Impostor, O=Other', False),
])
def test_only_verified_publisher_can_open_client(tmp_path, monkeypatch, status, subject, accepted):
    path = tmp_path / 'vendor.exe'
    path.write_bytes(b'test fixture')
    monkeypatch.setattr(native_updaters, 'native_updater', lambda package_id: (path, 'Razer USA Ltd.'))
    launched = []
    def run(command, **kwargs):
        assert command[:2] == ['powershell.exe', '-NoProfile']
        return SimpleNamespace(returncode=0, stdout=json.dumps({'status': status, 'subject': subject}))
    def launch(command):
        launched.append(command)
        return SimpleNamespace(pid=123)
    if accepted:
        result = native_updaters.launch_native_updater('razer-synapse', approved=True, run=run, launch=launch)
        assert result['status'] == 'client_opened'
        assert launched == [[str(path)]]
    else:
        with pytest.raises(ValueError, match='signature/publisher'):
            native_updaters.launch_native_updater('razer-synapse', approved=True, run=run, launch=launch)
        assert not launched
