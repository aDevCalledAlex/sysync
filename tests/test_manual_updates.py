import httpx
import yaml

from sysync.manual_updates import manual_update_inventory


def test_inventory_includes_unknown_and_owner_managed_but_ignores_chrome(tmp_path):
    (tmp_path / 'config/windows').mkdir(parents=True)
    (tmp_path / 'config/windows/programs.yaml').write_text(yaml.safe_dump({
        'manual': ['RustDesk.RustDesk', 'turn-up', 'driver'], 'chrome': ['messages'],
    }))
    (tmp_path / 'package_metadata.yaml').write_text(yaml.safe_dump({
        'RustDesk.RustDesk': {'windows_inventory': {'native_id': 'rust'}},
        'turn-up': {'windows_inventory': {'native_id': 'turn'}},
        'driver': {'inventory_only_on': ['windows'], 'reason': 'Owned by hardware vendor.'},
        'messages': {},
    }))
    def respond(request):
        return httpx.Response(200, json={
            'tag_name': '1.4.9', 'html_url': 'https://github.com/rustdesk/rustdesk/releases/tag/1.4.9',
        })
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        rows = manual_update_inventory(tmp_path, client, lambda native: {'rust': '1.4.7', 'turn': '1.3.2'}.get(native))
    indexed = {row['package_id']: row for row in rows}
    assert set(indexed) == {'RustDesk.RustDesk', 'turn-up', 'driver'}
    assert indexed['RustDesk.RustDesk']['status'] == 'update_available'
    assert indexed['turn-up']['status'] == 'unknown'
    assert indexed['turn-up']['update_owner'] == 'TurnUpUpdater service'
    assert 'HTTPS installer' in indexed['turn-up']['next_step']
    assert indexed['driver']['status'] == 'owner_managed'
    assert all(row['initiation_supported'] is False for row in rows)
