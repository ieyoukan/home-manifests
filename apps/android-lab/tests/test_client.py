import importlib.util
import json
import os
from pathlib import Path
import threading
import types
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from test_server import QueueFixture, server


spec = importlib.util.spec_from_file_location('deploy', Path(__file__).parents[1] / 'ci/deploy.py')
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class HttpTests(QueueFixture):
    def setUp(self):
        super().setUp()
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.http.lab = self.lab
        self.http.auth = server.Authentication.__new__(server.Authentication)
        self.http.auth.token = 'a' * 48
        self.http.auth.audience = ''
        self.http.worker = types.SimpleNamespace(is_alive=lambda: True)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.http.server_port}'
        self.client = deploy.Client('https://android.example.com', self.http.auth.token)
        self.client.url = self.url
        self.environment = patch.dict(os.environ, {'PUBLIC_URL': self.url})
        self.environment.start()

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(timeout=5)
        self.environment.stop()
        super().tearDown()

    def test_client_upload_to_http_api_and_duplicate_retry(self):
        apk = self.root / 'app.apk'
        apk.write_bytes(self.apk_content)
        payload = {**self.payload, 'apk': self.client.upload(apk)}
        headers = {'Content-Type': 'application/json', 'Idempotency-Key': 'http-run-1'}
        first = self.client.request('POST', '/api/jobs', json.dumps(payload).encode(), headers)
        second = self.client.request('POST', '/api/jobs', json.dumps(payload).encode(), headers)
        self.assertEqual(first['id'], second['id'])
        self.lab.step()
        self.assertEqual(self.client.request('GET', f"/api/jobs/{first['id']}")['status'], 'succeeded')

    def test_deployment_token_cannot_reserve_or_open_vnc(self):
        with self.assertRaises(RuntimeError):
            self.client.request('POST', '/api/lease', b'{}')
        with self.assertRaises(RuntimeError):
            self.client.request('GET', '/api/auth/vnc')

    def test_browser_mutations_require_the_public_origin(self):
        self.http.auth = types.SimpleNamespace(identify=lambda headers: ('member', 'member@example.com'))
        headers = {'Content-Type': 'application/json'}
        request = urllib.request.Request(self.url + '/api/lease', data=b'{}', headers=headers)
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        self.assertEqual(error.exception.code, 403)
        request.add_header('Origin', self.url)
        with urllib.request.urlopen(request) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(self.lab.owner, 'member@example.com')

    def test_webrtc_requires_the_current_browser_reservation(self):
        endpoint = '/api/webrtc/offer'
        offer = json.dumps({'type': 'offer', 'sdp': 'v=0\r\n'}).encode()
        with self.assertRaises(RuntimeError):
            self.client.request('POST', endpoint, offer)

        self.http.auth = types.SimpleNamespace(identify=lambda headers: ('member', 'member@example.com'))

        def start(origin):
            return urllib.request.urlopen(urllib.request.Request(self.url + endpoint, data=offer, headers={'Origin': origin}))

        with (
            patch.dict(os.environ, {'WEBRTC_PORT': '30960'}),
            patch.object(server, 'webrtc_request', return_value={'type': 'answer', 'sdp': 'v=0\r\n'}) as bridge,
        ):
            with self.assertRaises(urllib.error.HTTPError) as error:
                start(self.url)
            self.assertEqual(error.exception.code, 403)
            self.lab.reserve('member@example.com')
            with self.assertRaises(urllib.error.HTTPError) as error:
                start('https://example.invalid')
            self.assertEqual(error.exception.code, 403)
            bridge.assert_not_called()
            with start(self.url) as response:
                self.assertEqual(json.load(response)['type'], 'answer')
            bridge.assert_called_once_with('/offer', {'sdp': 'v=0\r\n', 'expires': self.lab.lease_until})
            self.lab.release('member@example.com')
            with self.assertRaises(urllib.error.HTTPError) as error:
                start(self.url)
            self.assertEqual(error.exception.code, 403)
            self.assertEqual(bridge.call_count, 1)


if __name__ == '__main__':
    unittest.main()
