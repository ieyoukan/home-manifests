import json
import stat
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from panel import ISSUER, HOST, create_app
from settings import validate, render

FIELDS = dict(vpn_ip='203.0.113.5', ike_id='@vpn.example.invalid', site='portal.internal.example.invalid',
              phone_ip='100.64.0.2', account='fixture-login',
              password='fixture-password', psk='fixture-shared-key')
AUD = 'a' * 64
OWNER = 'person@example.invalid'
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class TestHomeapp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'settings.json'
        self.status = Path(tmp.name) / 'status.json'
        self.client = create_app(self.path, self.status, AUD, OWNER).test_client()
        mock = patch('panel.PyJWKClient.get_signing_key_from_jwt', return_value=SimpleNamespace(key=KEY.public_key()))
        mock.start()
        self.addCleanup(mock.stop)

    def send(self, method='GET', claims=None, *, form=None, origin=None, auth=True, signing_key=KEY):
        body = {'exp': int(time.time())+30, 'iss': ISSUER, 'aud': [AUD], 'email': OWNER, **(claims or {})}
        token = jwt.encode(body, signing_key, algorithm='RS256')
        headers = {'Cf-Access-Jwt-Assertion': token} if auth else {}
        if origin:
            headers['Origin'] = origin
        return self.client.open('/vpn/', method=method, base_url=f'https://{HOST}', headers=headers, data=form)

    def test_access_and_origin_fail_closed(self):
        self.assertEqual(self.send(auth=False).status_code, 403)
        self.assertEqual(self.send(claims={'aud': ['wrong']}).status_code, 403)
        self.assertEqual(self.send(claims={'iss': 'https://other.invalid'}).status_code, 403)
        self.assertEqual(self.send(claims={'email': 'other@example.invalid'}).status_code, 403)
        self.assertEqual(self.send(claims={'exp': 1}).status_code, 403)
        wrong_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.assertEqual(self.send(signing_key=wrong_key).status_code, 403)
        self.assertEqual(self.send('POST', form=FIELDS, origin='https://elsewhere.invalid').status_code, 403)
        self.assertFalse(self.path.exists())

    def test_configuration_state_and_write_only_secrets(self):
        response = self.send('POST', form={**FIELDS, 'action': 'save'}, origin=f'https://{HOST}')
        self.assertEqual(response.status_code, 303)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved['password'], FIELDS['password'])
        self.assertEqual(saved['site'], FIELDS['site'])
        self.assertNotIn('site_ip', saved)
        self.status.write_text(json.dumps({'revision':saved['revision'], 'state':'failed'}))
        page = self.send()
        self.assertEqual(page.headers['Cache-Control'], 'no-store')
        text = page.get_data(as_text=True)
        self.assertIn('入力済み', text)
        self.assertIn('name="site"', text)
        self.assertNotIn('name="site_ip"', text)
        for field in ('account','password','psk'):
            self.assertNotIn(saved[field], text)
        self.assertIn('接続できませんでした', text)
        response = self.send('POST', form={'action': 'reconnect'}, origin=f'https://{HOST}')
        self.assertEqual(response.status_code, 303)
        latest = json.loads(self.path.read_text())
        self.assertNotEqual(latest['revision'], saved['revision'])
        self.assertEqual(latest['psk'], saved['psk'])

    def test_bad_values_not_echoed_or_saved(self):
        bad = 'never-echo-this\ninclude /etc/shadow'
        response = self.send('POST', form={**FIELDS, 'action':'save', 'psk':bad}, origin=f'https://{HOST}')
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('never-echo-this', response.get_data(as_text=True))
        self.assertFalse(self.path.exists())

    def test_render_checks_inputs_and_separates_secret_files(self):
        src = Path(__file__).resolve().parents[1]
        cfg = validate(FIELDS)
        bootstrap = render(cfg, '100.64.0.1', src)
        self.assertNotIn('company-relay.hosts', bootstrap)
        self.assertNotIn('oifname "pppcorp" ip daddr $site4 tcp dport 443', bootstrap['relay.nft'])
        self.assertIn('usepeerdns', bootstrap['company-relay'])
        out = render(cfg, '100.64.0.1', src, site_ip='192.0.2.80')
        self.assertIn('right=203.0.113.5', out['ipsec.conf'])
        self.assertIn('acl site dstdomain -n portal.internal.example.invalid', out['squid.conf'])
        self.assertIn('192.0.2.80 portal.internal.example.invalid', out['company-relay.hosts'])
        self.assertIn(FIELDS['psk'], out['ipsec.secrets'])
        self.assertIn(FIELDS['password'], out['chap-secrets'])
        for dest in ('relay.nft', 'squid.conf', 'company-relay.hosts'):
            for key in ('account', 'password', 'psk'):
                self.assertNotIn(FIELDS[key], out[dest])
        for bad in ('@/etc/shadow', '" arg', '\nfoo'):
            with self.assertRaises(ValueError):
                validate({**FIELDS, 'password':bad})


if __name__ == '__main__':
    unittest.main()
