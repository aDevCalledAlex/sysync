import httpx
import pytest

from sysync.vendor_releases import check_github_release, check_audio_release


@pytest.mark.parametrize(('body', 'status'), [('1.3.2', 'current'), ('1.3.3', 'update_available'), ('"1.3.3"', 'unknown'), ('<html>blocked</html>', 'unknown')])
def test_turnup_matches_installed_updater_plain_version_contract(body, status):
    def respond(request):
        assert request.method == 'GET'
        assert str(request.url) == 'https://2onuuro5f4.execute-api.us-east-1.amazonaws.com/Prod'
        return httpx.Response(200, text=body)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = check_audio_release('turn-up', '1.3.2', client)
    assert result.status == status
    assert result.installer_url is None


@pytest.mark.parametrize(('package_id', 'body', 'status'), [
    ('dirac-live', 'https://artifacts.connect.dirac.com/public/accord/release/win64/diraclive-v3.13.16-setup.exe', 'current'),
    ('dirac-live', 'https://artifacts.connect.dirac.com/public/accord/release/macos/diraclive-v3.13.16-setup.zip', 'unknown'),
    ('minidsp-device-console', 'version: 1.2.5\nfiles: []', 'update_available'),
    ('minidsp-device-console', '<html>Just a moment...</html>', 'unknown'),
    ('minidsp-device-console', 'version: [1,2,5]', 'unknown'),
])
def test_audio_vendor_feeds_require_product_and_comparable_release(package_id, body, status):
    installed = '3.13.16' if package_id == 'dirac-live' else '1.2.4'
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body))) as client:
        result = check_audio_release(package_id, installed, client)
    assert result.status == status
    assert result.release_url


def test_blocked_minidsp_feed_preserves_unknown_and_source():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(403))) as client:
        result = check_audio_release('minidsp-device-console', '1.2.4', client)
    assert result.status == 'unknown'
    assert '403' in result.reason
    assert result.release_url.endswith('/latest.yml')


@pytest.mark.parametrize(('body', 'status'), [
    ('https://us.download.nvidia.com/nvapp/client/11.0.9.251/NVIDIA_app_v11.0.9.251.exe', 'update_available'),
    ('https://us.download.nvidia.com/nvapp/client/11.0.9.251/NVIDIA_app_v11.0.8.100.exe', 'unknown'),
    ('https://example.com/nvapp/client/11.0.9.251/NVIDIA_app_v11.0.9.251.exe', 'unknown'),
])
def test_nvidia_requires_matching_version_on_official_download(body, status):
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body))) as client:
        assert check_audio_release('nvidia-app-11-0-5-420', '11.0.5.420', client).status == status


def test_audio_checks_preserve_product_and_edition():
    def respond(request):
        if request.url.host == 'sourceforge.net':
            return httpx.Response(200, json={'release': {
                'filename': '/1.4.2/EqualizerAPO-x64-1.4.2.exe',
                'url': 'https://sourceforge.net/projects/equalizerapo/files/1.4.2/EqualizerAPO-x64-1.4.2.exe/download',
                'sha256sum': 'a' * 64,
            }})
        return httpx.Response(200, text='Voicemeeter 2.1.3.0')
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        apo = check_audio_release('equalizer-apo', '1.3', client)
        banana = check_audio_release('voicemeeter-the-virtual-mixing-console', '2.0.6.8', client)
    assert apo.status == banana.status == 'update_available'
    assert apo.latest_version == '1.4.2'
    assert apo.installer_sha256 == 'a' * 64
    assert apo.installer_url == apo.release_url
    assert banana.latest_version == '2.1.3.0'


@pytest.mark.parametrize('body', ['Voicemeeter 1.1.3.0', 'Voicemeeter 2.1.3.0 Voicemeeter 2.1.2.2'])
def test_banana_never_uses_another_edition_or_ambiguous_page(body):
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body))) as client:
        assert check_audio_release('voicemeeter-the-virtual-mixing-console', '2.0.6.8', client).status == 'unknown'


def test_equalizer_feed_rejects_different_architecture():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
        'release': {'filename': '/1.4.2/EqualizerAPO-x86-1.4.2.exe'},
    }))) as client:
        assert check_audio_release('equalizer-apo', '1.3', client).status == 'unknown'


@pytest.mark.parametrize(('body', 'status'), [
    ('Version 1.6.9.11 Version 1.6.8.10', 'current'),
    ('Version 1.6.8.10 Version 1.6.9.11', 'unknown'),
    ('no release notes', 'unknown'),
])
def test_peace_uses_ordered_project_release_notes(body, status):
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body))) as client:
        assert check_audio_release('peace', '1.6.9.11', client).status == status


@pytest.mark.parametrize(('installed', 'latest', 'status'), [
    ('1.4.7', '1.4.9', 'update_available'),
    ('1.4.9', 'v1.4.9', 'current'),
    ('1.4.9.0', '1.4.9', 'current'),
    ('1.4.10', '1.4.9', 'unknown'),
    ('1.4.9-beta', '1.4.9', 'unknown'),
    (None, '1.4.9', 'unknown'),
])
def test_release_check_does_not_misreport_unknown_channel(installed, latest, status):
    def respond(request):
        assert request.method == 'GET'
        assert request.url.path == '/repos/rustdesk/rustdesk/releases/latest'
        return httpx.Response(200, json={
            'tag_name': latest,
            'html_url': f'https://github.com/rustdesk/rustdesk/releases/tag/{latest}',
        })
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert check_github_release('RustDesk.RustDesk', installed, client).status == status


@pytest.mark.parametrize('response', [
    httpx.Response(403),
    httpx.Response(200, json={'tag_name': '1.4.9', 'html_url': 'https://example.com'}),
    httpx.Response(200, json={'draft': True}),
    httpx.Response(200, text='not json'),
])
def test_failed_or_invalid_feed_is_unknown(response):
    with httpx.Client(transport=httpx.MockTransport(lambda request: response)) as client:
        result = check_github_release('RustDesk.RustDesk', '1.4.7', client)
    assert result.status == 'unknown'
    assert result.reason
