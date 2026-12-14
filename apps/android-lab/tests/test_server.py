import concurrent.futures
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt


spec = importlib.util.spec_from_file_location('server', Path(__file__).parents[1] / 'image/server.py')
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class FakeDevice:
    def __init__(self):
        self.events = []
        self.fail_disconnect = False

    def inspect(self, apk):
        return 'uk.youkan.test', 'uk.youkan.test.MainActivity'

    def reset(self):
        self.events.append('reset')

    def install(self, *arguments):
        self.events.append('install')

    def disconnect(self):
        if self.fail_disconnect:
            raise RuntimeError('VNC restart failed')
        self.events.append('disconnect')


class QueueFixture(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.device = FakeDevice()
        self.lab = server.Lab(self.root, self.device)
        self.lab.phase = 'ready'
        self.lab.disconnect_pending = False
        content = io.BytesIO()
        with zipfile.ZipFile(content, 'w') as archive:
            archive.writestr('AndroidManifest.xml', '<manifest/>')
        self.apk_content = content.getvalue()
        self.payload = {'kind': 'deploy', 'apk': self.upload(self.apk_content),
                        'commit': 'a' * 40, 'repository': 'example/app', 'run_url': 'https://github.com/example/app/actions/runs/1'}

    def tearDown(self):
        self.lab.db.close()
        self.directory.cleanup()

    def upload(self, content):
        digest = hashlib.sha256(content).hexdigest()
        directory = self.root / 'uploads' / digest
        directory.mkdir(exist_ok=True)
        (directory / '0').write_bytes(content)
        return {'sha256': digest, 'size': len(content), 'parts': 1}


class QueueTests(QueueFixture):
    def test_ci_waits_for_member_and_disconnects_before_reset(self):
        self.lab.reserve('member@example.com')
        job_id = self.lab.enqueue(self.payload, 'run-1')
        self.assertFalse(self.lab.step())
        self.assertEqual(self.device.events, [])
        self.lab.release('member@example.com')
        self.lab.step()
        self.lab.step()
        self.assertEqual(self.device.events, ['disconnect', 'reset', 'install'])
        self.assertEqual(self.lab.snapshot()['current']['commit'], 'a' * 40)
        self.assertEqual(self.lab.db.execute('SELECT status FROM jobs WHERE id=?', (job_id,)).fetchone()[0], 'succeeded')

    def test_concurrent_retries_create_one_job(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            ids = list(executor.map(lambda _: self.lab.enqueue(self.payload, 'run-1'), range(8)))
        self.assertEqual(len(set(ids)), 1)
        self.lab.step()
        self.assertEqual(self.device.events, ['reset', 'install'])
        altered = {**self.payload, 'commit': 'b' * 40}
        with self.assertRaises(server.Problem) as error:
            self.lab.enqueue(altered, 'run-1')
        self.assertEqual(error.exception.status, 409)

    def test_member_cannot_take_device_between_enqueue_and_execution(self):
        self.lab.enqueue(self.payload, 'run-1')
        with self.assertRaises(server.Problem):
            self.lab.reserve('member@example.com')

    def test_expired_lease_closes_existing_vnc_before_ci(self):
        self.lab.reserve('member@example.com')
        self.lab.enqueue(self.payload, 'run-1')
        self.lab.lease_until = time.time() - 1
        self.lab.step()
        self.assertEqual(self.device.events, ['disconnect'])
        self.assertIsNone(self.lab.owner)
        self.lab.step()
        self.assertEqual(self.device.events, ['disconnect', 'reset', 'install'])

    def test_disconnect_failure_keeps_ci_waiting(self):
        self.lab.reserve('member@example.com')
        self.lab.enqueue(self.payload, 'run-1')
        self.lab.release('member@example.com')
        self.device.fail_disconnect = True
        with patch.object(server.time, 'sleep'):
            self.lab.step()
        self.assertEqual(self.device.events, [])
        self.assertIsNotNone(self.lab.owner)
        self.assertTrue(self.lab.disconnect_pending)

    def test_invalid_upload_does_not_enter_queue(self):
        directory = self.root / 'uploads' / self.payload['apk']['sha256']
        (directory / '0').write_bytes(b'X' * len(self.apk_content))
        with self.assertRaises(server.Problem):
            self.lab.enqueue(self.payload, 'corrupt')
        self.assertEqual(self.lab.snapshot()['jobs'], [])

    def test_restarted_process_fails_interrupted_job_and_keeps_queued_job(self):
        running = self.lab.enqueue(self.payload, 'running')
        queued = self.lab.enqueue(self.payload, 'queued')
        self.lab.db.execute("UPDATE jobs SET status='running' WHERE id=?", (running,))
        self.lab.db.commit()
        self.lab.db.close()
        self.lab = server.Lab(self.root, self.device)
        states = {job['id']: job['status'] for job in self.lab.snapshot()['jobs']}
        self.assertEqual(states, {running: 'failed', queued: 'queued'})

    def test_camera_change_reinstalls_current_apk(self):
        self.lab.enqueue(self.payload, 'run-1')
        self.lab.step()
        self.lab.reserve('member@example.com')
        camera = self.upload((Path(__file__).parents[1] / 'image/camera.png').read_bytes())
        self.lab.enqueue({'kind': 'camera', 'camera': camera}, 'camera-1', 'member@example.com')
        self.lab.step()
        self.assertEqual(self.device.events, ['reset', 'install', 'reset', 'install'])
        self.assertEqual(self.lab.owner, 'member@example.com')
        self.assertTrue(Path(json.loads((self.root / 'camera.json').read_text())['path']).exists())

    def test_live_camera_change_preserves_the_running_app_and_reservation(self):
        self.lab.enqueue(self.payload, 'run-1')
        self.lab.step()
        self.lab.reserve('member@example.com')
        camera = self.upload((Path(__file__).parents[1] / 'image/camera.png').read_bytes())
        job = self.lab.enqueue({'kind': 'camera', 'camera': camera}, 'camera-1', 'member@example.com')
        with patch.dict(os.environ, {'LAB_CAMERA_DEVICE': '/dev/video0'}):
            self.lab.step()
        self.assertEqual(self.device.events, ['reset', 'install'])
        state = self.lab.snapshot()
        self.assertEqual(state['phase'], 'ready')
        self.assertEqual(state['current']['commit'], self.payload['commit'])
        self.assertEqual(state['lease']['owner'], 'member@example.com')
        self.assertEqual(next(item for item in state['jobs'] if item['id'] == job)['status'], 'succeeded')
        self.assertEqual(json.loads((self.root / 'camera.json').read_text())['path'],
                         str(self.root / 'artifacts' / camera['sha256']))

    def test_interrupted_reset_can_restore_last_successful_apk(self):
        self.lab.enqueue(self.payload, 'run-1')
        self.lab.step()
        self.lab.set_setting('current', None)
        self.lab.db.close()
        self.lab = server.Lab(self.root, self.device)
        restored = self.lab.perform({'kind': 'reset'})
        self.assertEqual(restored['commit'], self.payload['commit'])
        self.assertEqual(self.device.events, ['reset', 'install', 'reset', 'install'])

    def test_ci_without_camera_uses_default_instead_of_previous_member_fixture(self):
        (self.root / 'camera.json').write_text(json.dumps({'path': '/previous-camera.png'}))
        self.lab.enqueue(self.payload, 'run-1')
        self.lab.step()
        self.assertFalse((self.root / 'camera.json').exists())


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.auth = server.Authentication.__new__(server.Authentication)
        self.auth.token = 'a' * 48
        self.auth.issuer = 'https://example.cloudflareaccess.com'
        self.auth.audience = 'android-lab'
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_key = SimpleNamespace(key=self.key.public_key())
        self.auth.keys = SimpleNamespace(get_signing_key_from_jwt=lambda token: public_key)

    def test_member_identity_requires_a_token_for_this_application(self):
        with self.assertRaises(server.Problem):
            self.auth.identify({'Cf-Access-Authenticated-User-Email': 'Member@example.com'})
        claims = {'iss': self.auth.issuer, 'aud': self.auth.audience, 'exp': time.time() + 60,
                  'sub': 'member', 'email': 'Member@example.com'}
        token = jwt.encode(claims, self.key, algorithm='RS256')
        self.assertEqual(self.auth.identify({'Cf-Access-Jwt-Assertion': token}), ('member', 'member@example.com'))
        for override in ({'aud': 'another-app'}, {'exp': time.time() - 10}, {'sub': ''}):
            token = jwt.encode({**claims, **override}, self.key, algorithm='RS256')
            with self.assertRaises(server.Problem):
                self.auth.identify({'Cf-Access-Jwt-Assertion': token})

    def test_deployment_token_has_no_member_identity(self):
        self.assertEqual(self.auth.identify({'Authorization': 'Bearer ' + 'a' * 48}), ('ci', None))


class DeviceTests(unittest.TestCase):
    def test_reset_preserves_the_avd_configuration_and_discards_the_sd_card(self):
        with tempfile.TemporaryDirectory() as directory:
            avd = Path(directory) / 'emulator'
            avd.mkdir()
            config = avd / 'config.ini'
            config.write_text('hw.device.name=Samsung Galaxy S10')
            card = avd / 'sdcard.img'
            card.touch()
            with (
                patch.dict(os.environ, {'WORK_PATH': directory, 'ANDROID_HOME': '/opt/android'}),
                patch.object(server, 'supervisor', return_value='RUNNING') as supervisor,
                patch.object(server, 'adb', return_value='1') as adb,
            ):
                server.Device().reset()
            supervisor.assert_any_call('stop', 'device')
            supervisor.assert_any_call('start', 'device')
            self.assertEqual(adb.call_args_list[0].args, ('emu', 'kill'))
            self.assertTrue(config.exists())
            self.assertFalse(card.exists())

    def test_installs_digest_named_artifact_with_apk_extension(self):
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / ('a' * 64)
            artifact.write_bytes(b'apk contents')

            def adb(*args, **kwargs):
                if args[0] == 'install':
                    path = Path(args[1])
                    self.assertEqual(path.suffix, '.apk')
                    self.assertEqual(path.read_bytes(), artifact.read_bytes())
                return 'Status: ok'

            with patch.object(server, 'adb', side_effect=adb) as mock_adb:
                server.Device().install(artifact, 'uk.youkan.test', 'uk.youkan.test.MainActivity')
            self.assertEqual(mock_adb.call_count, 2)

    def test_launch_timeout_waits_for_a_permission_prompt_from_the_installed_app(self):
        permission = ('ActivityRecord{abc u0 com.google.android.permissioncontroller/'
                      'com.android.permissioncontroller.permission.ui.GrantPermissionsActivity t8}')
        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / 'artifact'
            artifact.touch()
            for requester in ('uk.youkan.test', 'uk.youkan.other'):
                with self.subTest(requester=requester):
                    activities = (
                        f'    topResumedActivity={permission}\n'
                        f'    * Hist  #1: {permission}\n'
                        f'      resultTo=ActivityRecord{{def u0 {requester}/.MainActivity t8}}\n'
                    )
                    with (
                        patch.object(server, 'adb', side_effect=['Success', 'Status: timeout', activities]),
                        patch.object(server.time, 'monotonic', side_effect=[0, 1, 21]),
                        patch.object(server.time, 'sleep'),
                    ):
                        if requester == 'uk.youkan.test':
                            server.Device().install(artifact, 'uk.youkan.test', '.MainActivity')
                        else:
                            with self.assertRaisesRegex(RuntimeError, 'Status: timeout'):
                                server.Device().install(artifact, 'uk.youkan.test', '.MainActivity')


if __name__ == '__main__':
    unittest.main()
