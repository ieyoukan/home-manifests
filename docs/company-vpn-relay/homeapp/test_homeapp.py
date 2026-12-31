import json
import stat
import tempfile
import time
import unittest
from html.parser import HTMLParser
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

    def test_paste_does_not_add_the_raw_text_to_the_save_form(self):
        page = self.send()
        text = page.get_data(as_text=True)

        class PasteControls(HTMLParser):
            in_form = False
            paste_box = False
            paste_button = False

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == 'form':
                    self.in_form = True
                if tag == 'textarea' and attrs.get('id') == 'vpn-guide':
                    self.paste_box = not self.in_form and 'name' not in attrs and 'form' not in attrs
                if tag == 'button' and attrs.get('id') == 'import-vpn-guide':
                    self.paste_button = not self.in_form and attrs.get('type') == 'button'

            def handle_endtag(self, tag):
                if tag == 'form':
                    self.in_form = False

        controls = PasteControls()
        controls.feed(text)
        self.assertTrue(controls.paste_box)
        self.assertTrue(controls.paste_button)
        self.assertFalse(self.path.exists())

    def test_long_vpn_hostname_can_be_entered_saved_and_copied(self):
        host = 'www5160ui.example.invalid'

        class Fields(HTMLParser):
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == 'input' and attrs.get('name') == 'vpn_ip':
                    self.endpoint = attrs

        fields = Fields()
        fields.feed(self.send().get_data(as_text=True))
        self.assertGreaterEqual(int(fields.endpoint.get('maxlength', '253')), len(host))
        response = self.send('POST', form={**FIELDS, 'vpn_ip': host, 'ike_id': '', 'action': 'save'}, origin=f'https://{HOST}')
        self.assertEqual(response.status_code, 303)
        page = self.send().get_data(as_text=True)
        fields.feed(page)
        self.assertEqual(fields.endpoint['value'], host)
        self.assertIn('data-copy="vpn_ip"', page)
        config = render(json.loads(self.path.read_text()), '100.64.0.1', Path(__file__).resolve().parents[1], vpn_ip='203.0.113.5')
        self.assertIn('right=203.0.113.5\n', config['ipsec.conf'])
        self.assertIn('rightid=203.0.113.5\n', config['ipsec.conf'])
        self.assertIn('lns = 203.0.113.5\n', config['xl2tpd.conf'])

    def test_target_field_accepts_literal_ipv4(self):
        target = '192.0.2.80'
        response = self.send('POST', form={**FIELDS, 'site': target, 'action': 'save'}, origin=f'https://{HOST}')
        self.assertEqual(response.status_code, 303)
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved['site'], target)
        self.assertNotIn('site_ip', saved)
        self.assertIn('192[.]0[.]2[.]80', self.send().get_data(as_text=True))
        src = Path(__file__).resolve().parents[1]
        config = render(saved, '100.64.0.1', src, site_ip=target)
        self.assertIn('acl site dstdomain -n 192.0.2.80\n', config['squid.conf'])
        self.assertIn('define site4 = 192.0.2.80\n', config['relay.nft'])
        for invalid in ('999.0.0.1', '127.0.0.1', 'https://web.example.invalid', '192.0.2.80:443'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate({**FIELDS, 'site': invalid})

    def test_conflicting_literal_target_is_rejected_before_saving(self):
        for target in (FIELDS['vpn_ip'], '10.0.2.2', '100.64.0.10'):
            with self.subTest(target=target):
                response = self.send('POST', form={**FIELDS, 'site': target, 'action': 'save'}, origin=f'https://{HOST}')
                self.assertEqual(response.status_code, 400)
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
