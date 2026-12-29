import httpx

from sysync.office_updates import CURRENT_CHANNEL_ID, check_office_release


def test_office_checks_only_matching_channel_and_published_build():
    body = '<tr><td>Current Channel</td><td>2609</td><td>20430.20092</td><td>date</td><td>date</td><td>end</td></tr>'
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body))) as client:
        result = check_office_release('16.0.20326.20158', f'http://officecdn.microsoft.com/pr/{CURRENT_CHANNEL_ID}', client)
    assert result.status == 'update_available'
    assert result.latest_version == '16.0.20430.20092'


def test_other_channel_is_unknown_without_network():
    def forbidden(request):
        raise AssertionError('Other channels must not use Current Channel metadata')
    with httpx.Client(transport=httpx.MockTransport(forbidden)) as client:
        assert check_office_release('16.0.20326.20158', 'other', client).status == 'unknown'


def test_changed_page_shape_is_unknown():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text='no table'))) as client:
        assert check_office_release('16.0.20326.20158', f'http://officecdn.microsoft.com/pr/{CURRENT_CHANNEL_ID}', client).status == 'unknown'
