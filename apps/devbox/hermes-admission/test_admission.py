import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from admission import Admission, Server, read_key

KEY = b'only-a-fake-test-key'


def request(address, method, path, body=None, key='test-1', auth=KEY):
    conn = http.client.HTTPConnection(*address, timeout=3)
    headers = {'Idempotency-Key': key, 'Content-Type': 'application/json'}
    if auth is not None:
        headers['Authorization'] = 'Bearer ' + auth.decode()
    try:
        conn.request(method, path, None if body is None else json.dumps(body), headers)
        resp = conn.getresponse()
        return resp.status, json.load(resp)
    finally:
        conn.close()


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = self.tmp.name
        self.app = Admission(self.db)
        self.addCleanup(self.app.close)
        self.server = Server(('127.0.0.1', 0), self.app, KEY)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = '/v1/async-jobs'

    def req(self, method, suffix='', **kw):
        return request(self.server.server_address, method, self.url + suffix, **kw)

    def submit(self, text='a', **kw):
        return self.req('POST', body={'input': text}, **kw)

    def test_auth_on_every_endpoint_and_invalid_payload(self):
        for auth in (None, b'wrong'):
            for method, suffix in [('POST', ''), ('GET', '/'+'1'*32), ('GET', '/'+'1'*32+'/result')]:
                self.assertEqual(self.req(method, suffix, auth=auth)[0], 401)
        self.assertEqual(self.submit(key='')[0], 400)
        self.assertEqual(self.submit(key=KEY.decode())[0], 400)
        self.assertEqual(self.submit(text=KEY.decode())[0], 400)
        self.assertEqual(self.submit(text=' ')[0], 400)
        self.assertEqual(self.req('POST', body={'input': 'a', 'model': 'x'})[0], 400)
        self.assertEqual(self.req('GET', '/'+'1'*32)[0], 404)

    def test_concurrent_retries_and_conflict(self):
        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            replies = list(pool.map(lambda _: self.submit(), range(24)))
        self.assertTrue(all(code == 202 for code, _ in replies))
        self.assertEqual(len({obj['id'] for _, obj in replies}), 1)
        self.assertEqual(sum(not obj['replayed'] for _, obj in replies), 1)
        self.assertEqual(self.submit('changed')[0], 409)
        self.assertIsNotNone(self.app.claim())
        self.assertIsNone(self.app.claim())

    def test_lost_response_restart_and_no_retry_of_uncertain_dispatch(self):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        conn.request('POST', self.url, '{"input":"a"}', {
            'Authorization': 'Bearer ' + KEY.decode(), 'Idempotency-Key': 'test-1',
            'Content-Type': 'application/json'})
        # The request arrived; deliberately never read its response.
        until = time.monotonic() + 2
        while (claimed := self.app.claim()) is None and time.monotonic() < until:
            time.sleep(.01)
        conn.close()
        self.assertIsNotNone(claimed)
        pending = self.submit('pending', key='test-2')[1]['id']
        self.server.shutdown()
        self.app.close()
        with self.assertRaises(Exception):
            read_key(Path(self.db) / 'absent')
        restarted = Admission(self.db)
        self.addCleanup(restarted.close)
        self.assertEqual(restarted.admit('test-1', 'a')[0], claimed['id'])
        self.assertEqual(restarted.get(claimed['id'])['state'], 'uncertain')
        self.assertEqual(restarted.claim()['id'], pending)
        self.assertIsNone(restarted.claim())

    def test_status_result_and_poll_resume(self):
        ident = self.submit()[1]['id']
        self.assertEqual(self.req('GET', f'/{ident}')[1]['state'], 'queued')
        self.assertEqual(self.req('GET', f'/{ident}/result')[0], 202)
        self.app.claim()
        calls = []

        def gateway(method, path, **kwargs):
            calls.append(method)
            if method == 'POST':
                return {'run_id': 'run-safe-1'}
            if len(calls) == 1:
                return {'status': 'running', 'tool': 'terminal', 'progress_at': 123}
            self.assertEqual(restarted.get(ident)['last_event'], 'tool.active')
            return {'status': 'completed', 'output': 'done ' + KEY.decode(), 'last_event': 'run.completed'}

        # Save a handle before interruption and exercise actual resume path.
        self.app.update(ident, run_id='run-safe-1')
        self.server.shutdown()
        self.app.close()
        restarted = Admission(self.db)
        self.addCleanup(restarted.close)
        restarted.work(restarted.claim(), gateway, KEY, interval=0)
        self.assertEqual(calls, ['GET', 'GET'])
        with Server(('127.0.0.1', 0), restarted, KEY) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
            thread.start()
            try:
                status = request(server.server_address, 'GET', f'{self.url}/{ident}')[1]
                self.assertEqual(status['state'], 'succeeded')
                self.assertEqual(status['progress_at'], 123)
                self.assertNotIn('output', status)
                self.assertEqual(request(server.server_address, 'GET', f'{self.url}/{ident}/result'),
                                 (200, {'id': ident, 'state': 'succeeded', 'output': 'done [REDACTED]'}))
            finally:
                server.shutdown()
                thread.join()

    def test_private_dotenv_and_single_owner(self):
        path = Path(self.tmp.name) / 'dotenv'
        path.write_text('UNRELATED=ignored\nAPI_SERVER_KEY="' + KEY.decode() + '"\n')
        os.chmod(path, 0o600)
        self.assertEqual(read_key(path), KEY)
        os.chmod(path, 0o644)
        with self.assertRaises(ValueError):
            read_key(path)
        with self.assertRaises(BlockingIOError):
            Admission(self.db)

    def test_uncertain_admission_is_never_reissued(self):
        ident = self.submit()[1]['id']
        calls = []

        def lost(method, path, **kwargs):
            calls.append(method)
            raise TimeoutError

        self.app.work(self.app.claim(), lost, KEY, interval=0)
        self.assertEqual(calls, ['POST'])
        self.assertEqual(self.submit()[1]['id'], ident)
        self.assertIsNone(self.app.claim())
        self.assertEqual(self.req('GET', f'/{ident}/result')[1]['state'], 'uncertain')
