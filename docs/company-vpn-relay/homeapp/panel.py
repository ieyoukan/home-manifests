import json
import os
import re
import subprocess
from uuid import uuid4

import jwt
from flask import Flask, abort, g, redirect, render_template, request
from jwt import PyJWKClient

from settings import FIELDS, INPUT, SECRETS, STATUS, atomic_json, validate

HOST = 'homeapp.youkan.uk'
ISSUER = 'https://p-nasi.cloudflareaccess.com'
PATH = '/vpn/'
TAILNET_STATUS = STATUS.with_name('tailnet.json')


def load(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def usable(site_ip):
    try:
        route = subprocess.run(['/usr/sbin/ip', '-j', 'route', 'get', site_ip], capture_output=True, timeout=2, check=True)
        return json.loads(route.stdout)[0].get('dev') == 'pppcorp' and subprocess.run(
            ['/usr/bin/systemctl', 'is-active', '--quiet', 'squid.service'], timeout=2).returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return False


def tail_address():
    try:
        out = subprocess.run(['/usr/bin/tailscale', 'ip', '-4'], capture_output=True, text=True, timeout=2, check=True)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def create_app(path=INPUT, status=STATUS, audience=None, owner=None):
    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = 8192
    audience = audience or os.getenv('HOMEAPP_ACCESS_AUD', '')
    owner = (owner or os.getenv('HOMEAPP_OWNER_EMAIL', '')).casefold()
    jwks = PyJWKClient(ISSUER + '/cdn-cgi/access/certs', timeout=4)

    @app.before_request
    def security():
        g.csp_nonce = uuid4().hex
        if request.host != HOST:
            abort(403)
        if not re.fullmatch('[a-f0-9]{64}', audience) or not owner:
            abort(503)
        if request.method == 'POST' and request.headers.get('Origin') != 'https://' + HOST:
            abort(403)
        token = request.headers.get('Cf-Access-Jwt-Assertion', '')
        if not token or len(token) > 8192:
            abort(403)
        try:
            if jwt.get_unverified_header(token).get('alg') != 'RS256':
                abort(403)
            key = jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, key, algorithms=['RS256'], audience=audience, issuer=ISSUER,
                                options={'require': ['iss', 'aud', 'exp', 'email']})
        except (jwt.PyJWTError, OSError, ValueError):
            abort(403)
        if not isinstance(claims['email'], str) or claims['email'].casefold() != owner:
            abort(403)

    @app.after_request
    def headers(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Content-Security-Policy'] = (
            f"default-src 'none'; script-src 'nonce-{g.csp_nonce}'; style-src 'unsafe-inline'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    @app.route(PATH, methods=['GET', 'POST'])
    def index():
        saved = load(path)
        if request.method == 'POST':
            if request.mimetype != 'application/x-www-form-urlencoded':
                abort(415)
            action = request.form.get('action', '')
            if action not in ('save', 'reconnect'):
                abort(400)
            raw = saved if action == 'reconnect' else {
                k: request.form.get(k, '') or (saved.get(k, '') if k in SECRETS else '') for k in FIELDS
            }
            try:
                cfg = validate(raw)
                atomic_json(path, {**cfg, 'revision': uuid4().hex})
            except ValueError:
                return render_template('panel.html', info='入力形式を確認してください。設定は保存されていません。', saved={}, ready=False), 400
            except OSError:
                abort(503)
            return redirect(PATH, code=303)

        runtime = load(status)
        ready = bool(saved.get('revision'))
        if not ready:
            info = '未設定'
        elif runtime.get('revision') != saved['revision']:
            info = '設定を反映しています。少し待って画面を更新してください。'
        elif runtime.get('state') == 'failed':
            info = '接続できませんでした。入力と会社VPNの接続条件を確認してください。'
        elif runtime.get('state') == 'dns_failed':
            info = '会社VPN側のDNSで対象ドメインのIPv4を取得できませんでした。対象ドメインとVPN側のDNSを確認してください。'
        elif runtime.get('state') == 'connected':
            site_ip = runtime.get('site_ip')
            info = '接続済み（会社向け経路あり）' if site_ip and usable(site_ip) else '切断（会社向け経路なし）'
        else:
            info = '会社VPNに接続しています。画面を更新して確認してください。'
        visible = {k: bool(saved.get(k)) if k in SECRETS else saved.get(k, '') for k in FIELDS}
        tailnet = load(TAILNET_STATUS)
        enrollment = tailnet.get('url', '')
        if not isinstance(enrollment, str) or not re.fullmatch(r'https://login\.tailscale\.com/a/[A-Za-z0-9_-]+', enrollment):
            enrollment = ''
        return render_template('panel.html', info=info, saved=visible, ready=ready,
                               proxy_host=tail_address(), pattern=visible['site'].replace('.', '[.]'),
                               enrollment=enrollment, tail_pending=tailnet.get('state') == 'NeedsMachineAuth')

    return app
