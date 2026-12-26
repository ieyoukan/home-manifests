"""Durable admission and one Hermes Runs dispatcher; Linux, Python 3.10+."""
import argparse
from contextlib import closing, contextmanager
import fcntl
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time
import uuid

ROOT = '/v1/async-jobs'
KEY_RE = re.compile(r'[A-Za-z0-9_.:-]{1,128}')
ROUTE = re.compile(ROOT + r'/([0-9a-f]{32})(/result)?')
ACTIVE = ('queued', 'running')
UPSTREAM_ACTIVE = ('queued', 'running', 'waiting_for_approval', 'stopping')
EVENTS = {'run.queued', 'run.started', 'run.running', 'run.stopping', 'run.completed',
          'run.failed', 'run.cancelled', 'run.interrupted', 'tool.started', 'tool.completed',
          'tool.progress', 'approval.request'}


def read_key(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ValueError('key file must be a private regular file owned by service user')
        data = file.read(256 * 1024 + 1)
    if len(data) > 256 * 1024:
        raise ValueError('key file too large')
    keys = re.findall(rb'(?m)^[ \t]*(?:export[ \t]+)?API_SERVER_KEY[ \t]*=([^\r\n]*)', data)
    if len(keys) != 1:
        raise ValueError('expected one API_SERVER_KEY assignment')
    key = keys[0].strip()
    if key[:1] in (b'"', b"'") and key[-1:] == key[:1]:
        key = key[1:-1]
    if not re.fullmatch(rb'[!#-\x26\x28-\x5b\x5d-~]{16,256}', key) or b'${' in key:
        raise ValueError('invalid API_SERVER_KEY syntax')
    return key


class GatewayError(Exception):
    def __init__(self, status):
        self.status = status


def gateway_request(key, method, path, *, body=None, idempotency=None):
    # Fixed loopback, no HTTP_PROXY, redirects, child processes, or inherited key.
    headers = {'Authorization': 'Bearer ' + key.decode(), 'Accept': 'application/json'}
    if body is not None:
        headers.update({'Content-Type': 'application/json', 'Idempotency-Key': idempotency})
    with closing(http.client.HTTPConnection('127.0.0.1', 8642, timeout=8)) as conn:
        conn.request(method, path, None if body is None else json.dumps(body), headers)
        response = conn.getresponse()
        if response.status != (202 if method == 'POST' else 200):
            raise GatewayError(response.status)
        data = response.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024 or not isinstance(obj := json.loads(data), dict):
            raise ValueError('invalid upstream response')
        return obj


class Admission:
    def __init__(self, directory):
        directory = Path(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ValueError('state directory must be private and owned by service user')
        self.lock = os.fdopen(os.open(directory / 'owner.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), 'rb')
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.path = directory / 'jobs.sqlite3'
            with self.db() as db:
                db.execute('''CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, key TEXT UNIQUE NOT NULL, input TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'queued', phase TEXT NOT NULL DEFAULT 'queued',
                    created REAL NOT NULL, started REAL, heartbeat REAL, finished REAL,
                    run_id TEXT, upstream_state TEXT, last_event TEXT, progress_at REAL, output TEXT, error TEXT)''')
                db.execute("""UPDATE jobs SET state='uncertain', phase='finished',
                    finished=?, error='dispatch_outcome_unknown' WHERE state='running' AND run_id IS NULL""", (time.time(),))
                db.execute("UPDATE jobs SET phase='resuming' WHERE state='running'")
        except BaseException:
            self.close()
            raise

    def close(self):
        self.lock.close()

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA synchronous=FULL')
            yield db

    def admit(self, key, text):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT id, input FROM jobs WHERE key=?', (key,)).fetchone()
            if row:
                return (row['id'] if row['input'] == text else None), True
            pending = db.execute("SELECT count(*) FROM jobs WHERE state IN ('queued', 'running')").fetchone()[0]
            if pending >= 32:
                return None, False
            ident = uuid.uuid4().hex
            db.execute('INSERT INTO jobs(id, key, input, created) VALUES (?, ?, ?, ?)', (ident, key, text, time.time()))
            return ident, False

    def get(self, ident):
        with self.db() as db:
            return db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()

    def claim(self):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM jobs WHERE state='running' LIMIT 1").fetchone()
            if row:
                if row['phase'] == 'resuming':
                    db.execute("UPDATE jobs SET phase='monitoring' WHERE id=?", (row['id'],))
                    return row
                return None
            row = db.execute("SELECT id FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
            if row:
                now = time.time()
                return db.execute("""UPDATE jobs SET state='running', phase='dispatching', started=?,
                    heartbeat=? WHERE id=? RETURNING *""", (now, now, row['id'])).fetchone()

    def update(self, ident, **fields):
        with self.db() as db:
            db.execute('UPDATE jobs SET ' + ', '.join(f'{key}=?' for key in fields) + ' WHERE id=?',
                       (*fields.values(), ident))

    def work(self, row, gateway, key, interval=5):
        ident, run_id = row['id'], row['run_id']
        latest_progress = row['progress_at']
        transport_errors = (OSError, http.client.HTTPException, ValueError)

        def finish(state, error=None, output=None):
            self.update(ident, state=state, phase='finished', finished=time.time(), error=error, output=output)

        if not run_id:
            try:
                response = gateway('POST', '/v1/runs', body={'input': row['input']}, idempotency='async-' + ident)
                run_id = response.get('run_id')
                if not isinstance(run_id, str) or not KEY_RE.fullmatch(run_id):
                    raise ValueError('missing run handle')
            except GatewayError as exc:
                if exc.status in (400, 401, 403, 409, 413, 422, 429):
                    return finish('failed', 'gateway_rejected')
                return finish('uncertain', 'dispatch_outcome_unknown')
            except transport_errors:
                return finish('uncertain', 'dispatch_outcome_unknown')
            self.update(ident, run_id=run_id)

        while time.time() < row['started'] + 3600:
            try:
                status = gateway('GET', '/v1/runs/' + run_id)
                upstream = status.get('status')
                if upstream not in (*UPSTREAM_ACTIVE, 'completed', 'failed', 'cancelled', 'interrupted', 'unknown'):
                    raise ValueError('unknown upstream state')
                event = status.get('last_event')
                if not isinstance(event, str) or event not in EVENTS:
                    event = 'tool.active' if isinstance(status.get('tool'), str) and status['tool'] else 'run.' + upstream
                now, progress = time.time(), status.get('progress_at')
                if type(progress) in (int, float) and (latest_progress or 0) < progress <= now:
                    latest_progress = progress
                self.update(ident, phase='monitoring', heartbeat=now, upstream_state=upstream,
                            last_event=event, progress_at=latest_progress)
                if upstream == 'completed':
                    output = status.get('output')
                    if not isinstance(output, str):
                        return finish('uncertain', 'missing_output')
                    return finish('succeeded', output=output.replace(key.decode(), '[REDACTED]'))
                if upstream in ('interrupted', 'unknown'):
                    return finish('uncertain', 'gateway_' + upstream)
                if upstream in ('failed', 'cancelled'):
                    return finish('failed', 'gateway_' + upstream)
            except GatewayError as exc:
                if exc.status in (401, 403, 404):
                    return finish('uncertain', 'run_unavailable')
                self.update(ident, phase='reconnecting', heartbeat=time.time())
            except transport_errors:
                self.update(ident, phase='reconnecting', heartbeat=time.time())
            time.sleep(interval)
        finish('uncertain', 'monitor_deadline')


class Server(ThreadingHTTPServer):
    request_queue_size = 32
    daemon_threads = True

    def __init__(self, address, app, key):
        if not key:
            raise ValueError('missing key')
        self.app, self.auth = app, b'Bearer ' + key
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        pass


class Handler(BaseHTTPRequestHandler):
    timeout = 8

    def log_message(self, *args):
        pass

    def reply(self, code, data, **headers):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def headers_one(self, name):
        values = self.headers.get_all(name, [])
        return values[0] if len(values) == 1 else ''

    def handle_job(self):
        if not hmac.compare_digest(self.headers_one('Authorization').encode('latin-1'), self.server.auth):
            return self.reply(401, {'error': 'unauthorized'}, **{'WWW-Authenticate': 'Bearer'})
        try:
            if self.command == 'POST' and self.path == ROOT:
                return self.submit()
            if self.command == 'GET' and (match := ROUTE.fullmatch(self.path)):
                row = self.server.app.get(match[1])
                if row is not None:
                    data = {k: row[k] for k in ('id', 'state')}
                    if not match[2]:
                        data.update({k: row[k] for k in ('phase', 'created', 'started', 'heartbeat', 'finished',
                                                         'upstream_state', 'last_event', 'progress_at', 'error')})
                        return self.reply(200, data)
                    if row['state'] in ACTIVE:
                        return self.reply(202, data, **{'Retry-After': '5'})
                    data.update({'output': row['output']} if row['state'] == 'succeeded' else {'error': row['error']})
                    return self.reply(200, data)
            return self.reply(404, {'error': 'not_found'})
        except sqlite3.Error:
            return self.reply(503, {'error': 'state_unavailable'}, **{'Retry-After': '2'})

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = handle_job

    def submit(self):
        key = self.headers_one('Idempotency-Key')
        length = self.headers_one('Content-Length')
        if (not KEY_RE.fullmatch(key) or self.server.auth[7:] in key.encode()
                or self.headers.get_all('Transfer-Encoding') or not re.fullmatch(r'[0-9]{1,9}', length)):
            return self.reply(400, {'error': 'invalid_headers'})
        if int(length) > 64 * 1024:
            return self.reply(413, {'error': 'payload_too_large'})
        if self.headers_one('Content-Type').split(';')[0].strip().lower() != 'application/json':
            return self.reply(415, {'error': 'expected_json'})
        try:
            raw = self.rfile.read(int(length))
            if len(raw) != int(length):
                raise ValueError
            # Object pairs reject ambiguous duplicate JSON keys.
            obj = json.loads(raw.decode('utf-8'), object_pairs_hook=lambda pairs: pairs)
            if len(obj) != 1 or obj[0][0] != 'input' or not isinstance(text := obj[0][1], str) or not text.strip():
                raise ValueError
            if self.server.auth[7:] in text.encode('utf-8'):
                raise ValueError
            if not raw.lstrip().startswith(b'{'):
                raise ValueError
        except (ValueError, TypeError, IndexError, KeyError, RecursionError):
            return self.reply(400, {'error': 'invalid_payload'})
        ident, replayed = self.server.app.admit(key, text)
        if ident is None:
            if replayed:
                return self.reply(409, {'error': 'idempotency_conflict'})
            return self.reply(503, {'error': 'queue_full'}, **{'Retry-After': '10'})
        path = ROOT + '/' + ident
        return self.reply(202, {'id': ident, 'replayed': replayed, 'status_url': path, 'result_url': path + '/result'},
                          Location=path, **{'Retry-After': '2'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--listen', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8643)
    parser.add_argument('--state-dir', type=Path, default=Path.home() / '.local/state/hermes-admission')
    parser.add_argument('--key-file', type=Path, default=Path.home() / '.hermes/.env')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        key = read_key(args.key_file)
        app = Admission(args.state_dir)
        server = Server((args.listen, args.port), app, key)
    except (OSError, ValueError, sqlite3.Error):
        raise SystemExit('admission startup failed: check key, state ownership/lock, or listener') from None

    def worker():
        try:
            while True:
                if row := app.claim():
                    app.work(row, lambda *args, **kwargs: gateway_request(key, *args, **kwargs), key)
                else:
                    time.sleep(.25)
        except Exception:
            print('admission worker stopped; supervisor restart required', flush=True)
            os._exit(1)

    threading.Thread(target=worker, daemon=True).start()
    with server:
        server.serve_forever()


if __name__ == '__main__':
    main()
