"""Single-device queue, browser leases, and APK deployment behind Cloudflare Access."""

import hashlib
import hmac
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from urllib.error import URLError
import uuid
import zipfile

from PIL import Image, UnidentifiedImageError
import jwt


DATA = Path(os.getenv('LAB_DATA', '/var/lib/android-lab'))
CHUNK_SIZE = 8 * 1024 * 1024
MAX_SIZE = 512 * 1024 * 1024
HEX = re.compile(r'[0-9a-f]{64}')


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


def run(arguments, timeout=60):
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError((result.stdout + result.stderr)[-4000:])
    return result.stdout


def adb(*arguments, timeout=60):
    return run(['adb', '-s', 'emulator-5554', *arguments], timeout)


def supervisor(action, program):
    arguments = ['supervisorctl', '-c', '/tmp/android-lab-supervisord.conf', action, program]
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=60)
    if result.returncode and not (action == 'status' and result.returncode == 3):
        raise RuntimeError((result.stdout + result.stderr)[-4000:])
    return result.stdout


def webrtc_request(path, payload):
    request = Request('http://127.0.0.1:8083' + path, data=json.dumps(payload).encode(),
                      headers={'Content-Type': 'application/json'})
    with urlopen(request, timeout=5) as response:
        return json.load(response) if response.status != 204 else None


def stop_webrtc():
    if os.getenv('WEBRTC_PORT'):
        try:
            webrtc_request('/stop', {})
        except URLError as error:
            if not isinstance(error.reason, ConnectionRefusedError):
                raise


class Device:
    def inspect(self, apk):
        tools = sorted(Path(os.environ['ANDROID_HOME']).glob('build-tools/*/aapt2'))
        if not tools:
            raise RuntimeError('Android SDK aapt2 is missing')
        badging = run([str(tools[-1]), 'dump', 'badging', str(apk)])
        package = re.search(r"^package: name='([^']+)'", badging, re.M)
        activity = re.search(r"^launchable-activity: name='([^']+)'", badging, re.M)
        if not package or not activity:
            raise RuntimeError('APK must contain a package and a launcher activity')
        return package[1], activity[1]

    def reset(self):
        stop_webrtc()
        # The launcher can exit while QEMU keeps running, so stop the Android
        # emulator itself before trusting the supervisor's device status.
        with suppress(RuntimeError, subprocess.TimeoutExpired):
            adb('emu', 'kill', timeout=5)
        status = supervisor('status', 'device')
        if 'RUNNING' in status or 'STARTING' in status:
            supervisor('stop', 'device')
        qemu_root = Path(os.environ['ANDROID_HOME']) / 'emulator' / 'qemu'
        deadline = time.monotonic() + 15
        while True:
            remaining = []
            for executable in Path('/proc').glob('[0-9]*/exe'):
                with suppress(OSError):
                    if executable.readlink().is_relative_to(qemu_root):
                        remaining.append(int(executable.parent.name))
            if not remaining:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError('The previous Android emulator did not stop')
            for pid in remaining:
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGTERM)
            time.sleep(1)
        # The emulator wipes Android's user data at startup. An AVD's optional
        # SD card is independent, so remove its image before starting.
        (Path(os.environ['WORK_PATH']) / 'emulator' / 'sdcard.img').unlink(missing_ok=True)
        supervisor('start', 'device')
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            try:
                if adb('shell', 'getprop', 'sys.boot_completed', timeout=10).strip() == '1':
                    adb('shell', 'cmd', 'package', 'list', 'packages', 'android', timeout=10)
                    if os.getenv('LAB_NVIDIA_XORG') == '1':
                        # Qt can restore a partially off-screen window after a device reset.
                        run(['wmctrl', '-r', 'Android Emulator -', '-e', '0,100,100,-1,-1'], timeout=5)
                    return
            except (RuntimeError, subprocess.TimeoutExpired):
                pass
            time.sleep(2)
        raise RuntimeError('Android boot timed out. Check the device stdout log.')

    def install(self, apk, package, activity):
        # The artifact is stored by digest, and ADB requires an .apk filename.
        with tempfile.TemporaryDirectory() as directory:
            install_path = Path(directory) / 'app.apk'
            install_path.symlink_to(apk.resolve())
            adb('install', str(install_path), timeout=180)
        output = adb('shell', 'am', 'start', '-W', '-n', shlex.quote(f'{package}/{activity}'))
        if re.search(r'Error|Exception|Status:\s*(?!ok)\S+', output):
            if re.search(r'^Status: timeout$', output, re.M) and self.wait_for_permission_prompt(package):
                return
            raise RuntimeError(output[-4000:])

    def wait_for_permission_prompt(self, package):
        # Android may wait for an answer before am start -W reports completion.
        # Only accept a system permission dialog that will return to this APK.
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                activities = adb('shell', 'dumpsys', 'activity', 'activities', timeout=5)
            except (RuntimeError, subprocess.TimeoutExpired):
                return False
            resumed = re.search(
                r'topResumedActivity=(ActivityRecord\{[^\n]* '
                r'com\.(?:google\.)?android\.permissioncontroller/[^\s]*\.GrantPermissionsActivity [^\n]*\})',
                activities,
            )
            if resumed:
                for entry in re.split(r'(?m)^[ \t]*\* Hist\s+#\d+: ', activities)[1:]:
                    header, _, details = entry.partition('\n')
                    if header.rstrip() == resumed[1] and re.search(
                        rf'(?m)^[ \t]*resultTo=ActivityRecord\{{[^\n]* {re.escape(package)}/\S+ ', details,
                    ):
                        return True
            time.sleep(2)
        return False

    def disconnect(self):
        stop_webrtc()
        supervisor('restart', 'vnc_server')


class Lab:
    def __init__(self, root, device):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        (root / 'uploads').mkdir(exist_ok=True)
        (root / 'artifacts').mkdir(exist_ok=True)
        self.device = device
        self.lock = threading.RLock()
        self.db = sqlite3.connect(root / 'jobs.sqlite3', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('''CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, request_key TEXT UNIQUE, payload TEXT NOT NULL,
            owner TEXT, status TEXT NOT NULL, created REAL NOT NULL,
            finished REAL, error TEXT, result TEXT)''')
        self.db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)')
        self.db.execute("UPDATE jobs SET status='failed', error='Process restarted during deployment', finished=? WHERE status='running'", (time.time(),))
        self.db.commit()
        self.wake = threading.Event()
        self.previews = None
        self.phase = 'starting'
        self.error = None
        self.owner = None
        self.lease_until = 0
        self.disconnect_pending = True

    def setting(self, key):
        row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_setting(self, key, value):
        self.db.execute('INSERT OR REPLACE INTO settings VALUES (?, ?)', (key, json.dumps(value)))
        self.db.commit()

    def snapshot(self):
        with self.lock:
            jobs = [dict(row) for row in self.db.execute(
                'SELECT id, status, created, finished, error, result FROM jobs ORDER BY created DESC LIMIT 20')]
            for job in jobs:
                job['result'] = json.loads(job['result']) if job['result'] else None
            return {'phase': self.phase, 'error': self.error, 'current': self.setting('current'),
                    'previews': self.previews.targets if self.previews else {},
                    'preview_error': bool(self.previews and self.previews.failure),
                    'deployed': self.setting('previews') or {},
                    'lease': {'owner': self.owner, 'until': self.lease_until}, 'jobs': jobs}

    def reserve(self, owner, expected=None):
        with self.lock:
            if expected is not None:
                current = self.setting('current') or {}
                if current.get('repository') != 'camereon-dev/camereon' or current.get('commit') != expected:
                    raise Problem(409, '対象のビルドが変わりました。再配信してください。')
            if self.owner == owner and self.lease_until > time.time():
                self.lease_until = time.time() + 15 * 60
                return
            pending = self.db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running')").fetchone()[0]
            if self.owner or self.disconnect_pending or pending or self.phase not in ('ready', 'error'):
                raise Problem(409, 'Device is busy. Wait until deployments and reservations finish.')
            self.owner = owner
            self.lease_until = time.time() + 15 * 60

    def require_owner(self, owner):
        if not owner or self.owner != owner or self.lease_until <= time.time():
            raise Problem(403, 'Reserve the device first')

    def release(self, owner):
        with self.lock:
            self.require_owner(owner)
            self.lease_until = 0
            self.disconnect_pending = True
            self.wake.set()

    def assemble(self, upload, kind):
        if not isinstance(upload, dict):
            raise Problem(400, 'Upload metadata is required')
        digest, size, parts = upload.get('sha256', ''), upload.get('size'), upload.get('parts')
        maximum = CHUNK_SIZE if kind == 'camera' else MAX_SIZE
        if not isinstance(digest, str) or not HEX.fullmatch(digest):
            raise Problem(400, 'Invalid upload digest')
        if type(size) is not int or not 0 < size <= maximum:
            raise Problem(400, 'Invalid upload size')
        if type(parts) is not int or parts != (size + CHUNK_SIZE - 1) // CHUNK_SIZE:
            raise Problem(400, 'Invalid chunk count')
        artifact = self.root / 'artifacts' / digest
        if artifact.exists() and artifact.stat().st_size == size:
            return str(artifact)
        directory = self.root / 'uploads' / digest
        temporary = self.root / 'artifacts' / f'{digest}.{uuid.uuid4().hex}.tmp'
        checksum = hashlib.sha256()
        try:
            with temporary.open('wb') as output:
                for index in range(parts):
                    source = directory / str(index)
                    expected = min(CHUNK_SIZE, size - index * CHUNK_SIZE)
                    if not source.exists() or source.stat().st_size != expected:
                        raise Problem(400, f'Missing or incomplete upload chunk {index}')
                    content = source.read_bytes()
                    checksum.update(content)
                    output.write(content)
            if checksum.hexdigest() != digest:
                raise Problem(400, 'Upload checksum mismatch')
            if kind == 'apk':
                try:
                    with zipfile.ZipFile(temporary) as archive:
                        if 'AndroidManifest.xml' not in archive.namelist():
                            raise Problem(400, 'Upload a single installable APK')
                except zipfile.BadZipFile:
                    raise Problem(400, 'Invalid APK')
            else:
                try:
                    with Image.open(temporary) as image:
                        if image.format not in ('PNG', 'JPEG') or image.width * image.height > 16_777_216:
                            raise Problem(400, 'Use a PNG or JPEG camera image of up to 16 megapixels')
                        image.load()
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                    raise Problem(400, 'Invalid camera image')
            temporary.replace(artifact)
            shutil.rmtree(directory, ignore_errors=True)
            return str(artifact)
        finally:
            temporary.unlink(missing_ok=True)

    def enqueue(self, payload, request_key, owner=None):
        if not isinstance(payload, dict) or payload.get('kind') not in ('deploy', 'reset', 'camera'):
            raise Problem(400, 'Invalid job kind')
        if not request_key or len(request_key) > 200:
            raise Problem(400, 'An Idempotency-Key of up to 200 characters is required')
        encoded = json.dumps(payload, sort_keys=True)
        # Serialize finalization and admission with leases and the worker.
        with self.lock:
            old = self.db.execute('SELECT * FROM jobs WHERE request_key=?', (request_key,)).fetchone()
            if old:
                if old['payload'] != encoded or old['owner'] != owner:
                    raise Problem(409, 'Idempotency-Key was used for a different request')
                return old['id']
            if owner:
                self.require_owner(owner)
            count = self.db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running')").fetchone()[0]
            if count >= 10:
                raise Problem(429, 'Deployment queue is full')
            kind = payload['kind']
            if kind == 'deploy':
                if not re.fullmatch(r'[0-9a-f]{40,64}', str(payload.get('commit', ''))):
                    raise Problem(400, 'A full commit SHA is required')
                for field in ('repository', 'run_url'):
                    if not isinstance(payload.get(field), str) or len(payload[field]) > 500:
                        raise Problem(400, f'Invalid {field}')
                self.assemble(payload.get('apk'), 'apk')
            if 'camera' in payload:
                self.assemble(payload['camera'], 'camera')
            if kind == 'camera' and 'camera' not in payload:
                raise Problem(400, 'Camera image is required')
            job_id = uuid.uuid4().hex
            self.db.execute('INSERT INTO jobs (id, request_key, payload, owner, status, created) VALUES (?, ?, ?, ?, ?, ?)',
                            (job_id, request_key, encoded, owner, 'queued', time.time()))
            self.db.commit()
            self.wake.set()
            return job_id

    def perform(self, payload):
        kind = payload['kind']
        change_camera = kind == 'camera' and bool(os.getenv('LAB_CAMERA_DEVICE'))
        with self.lock:
            current = self.setting('current') or self.setting('last_success')
        if kind == 'deploy':
            current = {key: payload[key] for key in ('apk', 'commit', 'repository', 'run_url')}
        package = activity = None
        if current and not change_camera:
            apk = self.root / 'artifacts' / current['apk']['sha256']
            package, activity = self.device.inspect(apk)
        if 'camera' in payload:
            image = self.root / 'artifacts' / payload['camera']['sha256']
            temporary = self.root / 'camera.tmp'
            temporary.write_text(json.dumps({'path': str(image)}))
            temporary.replace(self.root / 'camera.json')
            if change_camera:
                return current
        elif kind == 'deploy':
            (self.root / 'camera.json').unlink(missing_ok=True)
        with self.lock:
            self.set_setting('current', None)
        self.device.reset()
        if current:
            self.device.install(apk, package, activity)
            current['package'] = package
        with self.lock:
            self.set_setting('current', current)
            self.set_setting('last_success', current)
        return current

    def cleanup(self):
        # Retain ten completed jobs, the active APK, camera, and every queued job.
        self.db.execute("DELETE FROM jobs WHERE id IN (SELECT id FROM jobs WHERE status IN ('succeeded', 'failed') ORDER BY created DESC LIMIT -1 OFFSET 10)")
        self.db.commit()
        keep = set()
        payloads = [json.loads(row[0]) for row in self.db.execute('SELECT payload FROM jobs')]
        for key in ('current', 'last_success'):
            current = self.setting(key)
            if current:
                payloads.append(current)
        camera_file = self.root / 'camera.json'
        if camera_file.exists():
            keep.add(Path(json.loads(camera_file.read_text())['path']).name)
        for payload in payloads:
            for field in ('apk', 'camera'):
                if field in payload:
                    keep.add(payload[field]['sha256'])
        for artifact in (self.root / 'artifacts').iterdir():
            if artifact.name not in keep:
                artifact.unlink()
        for directory in (self.root / 'uploads').iterdir():
            if directory.stat().st_mtime < time.time() - 86400:
                shutil.rmtree(directory, ignore_errors=True)

    def step(self):
        with self.lock:
            if self.owner and self.lease_until <= time.time():
                self.disconnect_pending = True
            if self.disconnect_pending:
                self.phase = 'disconnecting'
                action = 'disconnect'
                job = None
            else:
                job = self.db.execute("SELECT * FROM jobs WHERE status='queued' AND (? IS NULL OR owner=?) ORDER BY created LIMIT 1",
                                      (self.owner, self.owner)).fetchone()
                if not job:
                    return False
                action = 'job'
                if not (os.getenv('LAB_CAMERA_DEVICE') and json.loads(job['payload'])['kind'] == 'camera'):
                    self.phase = 'deploying'
                self.db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
                self.db.commit()
        try:
            if action == 'disconnect':
                self.device.disconnect()
            else:
                result = self.perform(json.loads(job['payload']))
                with self.lock:
                    self.db.execute("UPDATE jobs SET status='succeeded', finished=?, result=? WHERE id=?",
                                    (time.time(), json.dumps(result), job['id']))
                    self.db.commit()
            with self.lock:
                if action == 'job':
                    self.error = None
                self.phase = 'error' if self.error else 'ready'
        except Exception as error:
            print(f'{action} failed: {error}', flush=True)
            with self.lock:
                self.phase, self.error = 'error', str(error)[-4000:]
                if job:
                    self.db.execute("UPDATE jobs SET status='failed', finished=?, error=? WHERE id=?",
                                    (time.time(), self.error, job['id']))
                    self.db.commit()
            # Keep the reservation until VNC connections have been closed.
            if action == 'disconnect':
                time.sleep(2)
                return True
        with self.lock:
            if action == 'disconnect':
                self.owner, self.lease_until = None, 0
                self.disconnect_pending = False
            self.cleanup()
            if self.previews and action == 'disconnect' and self.previews.targets:
                self.previews.wake.set()
        return True

    def work(self):
        try:
            self.perform({'kind': 'reset'})
            with self.lock:
                self.phase = 'ready'
        except Exception as error:
            with self.lock:
                self.phase, self.error = 'error', str(error)[-4000:]
        while True:
            self.wake.clear()
            if not self.step():
                self.wake.wait(1)


class Authentication:
    def __init__(self):
        self.token = os.environ['DEPLOY_TOKEN']
        if len(self.token) < 32:
            raise RuntimeError('DEPLOY_TOKEN must have at least 32 characters')
        self.issuer = os.getenv('ACCESS_TEAM_DOMAIN', '').rstrip('/')
        self.audience = os.getenv('ACCESS_AUD', '')
        if self.issuer or self.audience:
            if not re.fullmatch(r'https://[a-z0-9-]+\.cloudflareaccess\.com', self.issuer) or not self.audience:
                raise RuntimeError('Set both ACCESS_TEAM_DOMAIN and ACCESS_AUD for browser access')
            self.keys = jwt.PyJWKClient(f'{self.issuer}/cdn-cgi/access/certs', timeout=5)

    def identify(self, headers):
        authorization = headers.get('Authorization', '')
        if hmac.compare_digest(authorization, 'Bearer ' + self.token):
            return 'ci', None
        assertion = headers.get('Cf-Access-Jwt-Assertion')
        if not assertion or not self.audience:
            raise Problem(401, 'Sign in through Cloudflare Access')
        try:
            signing_key = self.keys.get_signing_key_from_jwt(assertion)
            claims = jwt.decode(assertion, signing_key.key, algorithms=['RS256'],
                                audience=self.audience, issuer=self.issuer,
                                options={'require': ['exp', 'iss', 'aud']})
        except jwt.PyJWTError as error:
            raise Problem(401, 'Invalid Cloudflare Access token') from error
        email = claims.get('email')
        if not claims.get('sub') or not isinstance(email, str) or not re.fullmatch(r'[^\s@]+@[^\s@]+', email):
            raise Problem(401, 'Sign in with a member account')
        return 'member', email.lower()


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        self.connection.settimeout(60)

    def log_message(self, format, *arguments):
        # Paths contain upload digests and job IDs. Headers and bodies stay out of logs.
        print(f'{self.address_string()} {format % arguments}', flush=True)

    def respond(self, status, value, content_type='application/json'):
        content = json.dumps(value).encode() if content_type == 'application/json' else value
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if status >= 400:
            self.send_header('Connection', 'close')
            self.close_connection = True
        self.end_headers()
        self.wfile.write(content)

    def body(self, limit):
        try:
            size = int(self.headers.get('Content-Length', '-1'))
        except ValueError:
            raise Problem(400, 'Invalid Content-Length')
        if not 0 < size <= limit or self.headers.get('Transfer-Encoding'):
            raise Problem(413, 'Invalid request size')
        content = self.rfile.read(size)
        if len(content) != size:
            raise Problem(400, 'Incomplete request body')
        return content

    def handle_request(self):
        try:
            self.route()
        except Problem as error:
            self.respond(error.status, {'error': error.message})
        except (json.JSONDecodeError, UnicodeDecodeError):
            self.respond(400, {'error': 'Invalid JSON'})
        except Exception as error:
            print(f'Request failed: {error}', flush=True)
            self.respond(500, {'error': 'Request failed. Check the control log.'})

    do_GET = handle_request
    do_POST = handle_request
    do_PUT = handle_request

    def route(self):
        path = urlsplit(self.path).path
        lab, auth = self.server.lab, self.server.auth
        if self.command == 'GET' and path == '/healthz':
            self.respond(200 if self.server.worker.is_alive() else 503, {'status': 'ok' if self.server.worker.is_alive() else 'worker stopped'})
            return
        role, owner = auth.identify(self.headers)
        if self.command == 'GET':
            if path == '/api/auth':
                self.respond(200, {})
            elif path == '/api/auth/vnc':
                with lab.lock:
                    lab.require_owner(owner)
                    if lab.phase != 'ready' or lab.disconnect_pending:
                        raise Problem(403, 'Device is preparing')
                self.respond(200, {})
            elif path == '/':
                self.respond(200, Path(__file__).with_name('index.html').read_bytes(), 'text/html; charset=utf-8')
            elif path == '/rtc.js':
                self.respond(200, Path(__file__).with_name('rtc.js').read_bytes(), 'text/javascript; charset=utf-8')
            elif path == '/api/status':
                self.respond(200, {**lab.snapshot(), 'user': owner, 'webrtc': bool(os.getenv('WEBRTC_PORT')),
                                   'webcam': bool(os.getenv('LAB_WEBCAM_FRAME'))})
            elif re.fullmatch(r'/api/jobs/[a-f0-9]{32}', path):
                with lab.lock:
                    job = lab.db.execute('SELECT id, status, error, result FROM jobs WHERE id=?', (path.rsplit('/', 1)[-1],)).fetchone()
                if not job:
                    raise Problem(404, 'Job not found')
                self.respond(200, dict(job))
            else:
                raise Problem(404, 'Not found')
            return
        if role == 'member' and self.headers.get('Origin') != os.environ['PUBLIC_URL'].rstrip('/'):
            raise Problem(403, 'Invalid request origin')
        if self.command == 'PUT':
            match = re.fullmatch(r'/api/uploads/([a-f0-9]{64})/([0-9]{1,2})', path)
            if not match or int(match[2]) >= MAX_SIZE // CHUNK_SIZE:
                raise Problem(400, 'Invalid upload path')
            if role == 'member':
                with lab.lock:
                    lab.require_owner(owner)
            content = self.body(CHUNK_SIZE)
            with lab.lock:
                lab.cleanup()
                if shutil.disk_usage(lab.root).free < len(content) + 16 * 1024 * 1024:
                    raise Problem(507, 'Upload storage is full')
            directory = lab.root / 'uploads' / match[1]
            directory.mkdir(exist_ok=True)
            temporary = directory / uuid.uuid4().hex
            temporary.write_bytes(content)
            temporary.replace(directory / str(int(match[2])))
            os.utime(directory, None)
            self.respond(200, {})
        elif path == '/api/preview':
            if role != 'member' or not lab.previews:
                raise Problem(403, 'A member account is required')
            value = json.loads(self.body(1024))
            if (not isinstance(value, dict) or not re.fullmatch('[0-9a-f]{40}', str(value.get('sha')))
                    or not lab.previews.request(str(value.get('pr')), value['sha'])):
                raise Problem(409, 'PR のラベルと最新のコミットを確認してください。')
            self.respond(202, {})
        elif path in ('/api/lease', '/api/release'):
            if role != 'member':
                raise Problem(403, 'A member account is required')
            # Consume the small JSON body before reusing this HTTP connection.
            value = json.loads(self.body(1024))
            if not isinstance(value, dict):
                raise Problem(400, 'Invalid lease request')
            if path == '/api/lease':
                lab.reserve(owner, value.get('sha'))
            else:
                lab.release(owner)
            self.respond(200, lab.snapshot())
        elif path == '/api/webrtc/offer':
            if role != 'member':
                raise Problem(403, 'A member account is required')
            if not os.getenv('WEBRTC_PORT'):
                raise Problem(503, 'WebRTC is not configured')
            offer = json.loads(self.body(48 * 1024))
            if not isinstance(offer, dict) or not isinstance(offer.get('sdp'), str) or offer.get('type') != 'offer':
                raise Problem(400, 'Invalid WebRTC offer')
            with lab.lock:
                lab.require_owner(owner)
                if lab.phase != 'ready' or lab.disconnect_pending:
                    raise Problem(409, 'Device is preparing')
                try:
                    answer = webrtc_request('/offer', {'sdp': offer['sdp'], 'expires': lab.lease_until})
                except (URLError, TimeoutError) as error:
                    raise Problem(503, 'WebRTC connection could not be started') from error
            with suppress(RuntimeError, subprocess.TimeoutExpired, ValueError):
                answer['window'] = json.loads(run(['python3', str(Path(__file__).with_name('window.py'))], 2))
            self.respond(200, answer)
        elif path == '/api/jobs':
            payload = json.loads(self.body(8192))
            if role == 'ci' and (not isinstance(payload, dict) or payload.get('kind') != 'deploy'):
                raise Problem(403, 'Deployment token only permits APK deployments')
            if role == 'member' and (not isinstance(payload, dict) or payload.get('kind') not in ('reset', 'camera')):
                raise Problem(403, 'Use CI to deploy an APK')
            job_id = lab.enqueue(payload, self.headers.get('Idempotency-Key'), owner)
            self.respond(202, {'id': job_id, 'url': f"{os.environ['PUBLIC_URL'].rstrip('/')}/?job={job_id}"})
        else:
            raise Problem(404, 'Not found')


if __name__ == '__main__':
    lab = Lab(DATA, Device())
    server = ThreadingHTTPServer(('127.0.0.1', 8081), Handler)
    server.lab, server.auth = lab, Authentication()
    server.worker = threading.Thread(target=lab.work, daemon=True)
    if os.getenv('CAMEREON_PREVIEWS') == '1':
        from previews import Previews
        lab.previews = Previews(lab)
        threading.Thread(target=lab.previews.work, daemon=True).start()
    server.worker.start()
    server.serve_forever()
