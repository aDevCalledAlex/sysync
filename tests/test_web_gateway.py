from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread

from sysync.web_undeclared_resolver import _get, _post_json


def test_api_connects_to_loopback_with_gateway_routing_host() -> None:
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.command, self.path, self.headers['Host'], None))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.command, self.path, self.headers['Host'], payload))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"decisions":[]}')

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f'http://127.0.0.1:{server.server_port}'
            assert _get(f'{origin}/api/health') == 200
            assert _post_json(f'{origin}/api/resolve/packages', {'candidates': []}) == {'decisions': []}
        finally:
            server.shutdown()
            thread.join()

    assert requests == [
        ('GET', '/api/health', 'sysync.localhost:4170', None),
        ('POST', '/api/resolve/packages', 'sysync.localhost:4170', {'candidates': []}),
    ]
