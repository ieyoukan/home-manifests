import json
import os
import pwd
import re
import stat
import subprocess
import time
from pathlib import Path

from settings import INPUT, STATUS, atomic_json, atomic_write, render

TEMPLATES = Path(__file__).resolve().parents[1]
CONFIG = {
    'relay.nft': ('/etc/nftables.conf', 0o644),
    'squid.conf': ('/etc/squid/squid.conf', 0o644),
    'company-relay.hosts': ('/etc/squid/company-relay.hosts', 0o644),
    'ipsec.conf': ('/etc/ipsec.conf', 0o600),
    'ipsec.secrets': ('/etc/ipsec.secrets', 0o600),
    'xl2tpd.conf': ('/etc/xl2tpd/xl2tpd.conf', 0o600),
    'company-relay': ('/etc/ppp/peers/company-relay', 0o600),
    'chap-secrets': ('/etc/ppp/chap-secrets', 0o600),
}
SYSTEMCTL = '/usr/bin/systemctl'
DAEMONS = ('squid.service', 'xl2tpd.service', 'strongswan-starter.service')


def call(*args, output=False, timeout=20):
    return subprocess.run(args, check=True, timeout=timeout, text=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE if output else subprocess.DEVNULL, stderr=subprocess.DEVNULL).stdout


def load_request():
    expected = pwd.getpwnam('homeapp-vpn').pw_uid
    fd = os.open(INPUT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != expected or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError('unsafe request file')
        raw = json.loads(f.read(8193)) if info.st_size <= 8192 else None
    if not isinstance(raw, dict) or not isinstance(raw.get('revision'), str) or not re.fullmatch('[0-9a-f]{32}', raw['revision']):
        raise ValueError('invalid revision')
    return raw


def wait_for(check, attempts):
    for _ in range(attempts):
        try:
            if value := check():
                return value
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        time.sleep(1)
    raise TimeoutError('relay unavailable')


def dial():
    control = '/run/xl2tpd/l2tp-control'
    fd = os.open(control, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISFIFO(st.st_mode) or st.st_uid != 0:
            raise ValueError('unexpected xl2tpd control')
        os.write(fd, b'c company-relay\n')
    finally:
        os.close(fd)
    return True


def apply_new(raw):
    relay_ip = wait_for(lambda: call('/usr/bin/tailscale', 'ip', '-4', output=True, timeout=2).strip(), 15)
    rendered = render(raw, relay_ip, TEMPLATES)
    call(SYSTEMCTL, 'stop', *DAEMONS)
    for key, (filename, mode) in CONFIG.items():
        atomic_write(Path(filename), rendered[key], mode)
    call('/usr/sbin/nft', '-c', '-f', '/etc/nftables.conf')
    call('/usr/sbin/squid', '-k', 'parse')
    call('/usr/sbin/nft', '-f', '/etc/nftables.conf')
    call(SYSTEMCTL, 'start', 'strongswan-starter.service', 'xl2tpd.service')
    # The daemon's systemd unit can be active before the IKE control socket is ready.
    wait_for(lambda: call('/usr/sbin/ipsec', 'status', output=True, timeout=3) is not None, 5)
    call('/usr/sbin/ipsec', 'up', 'company-relay', timeout=35)
    wait_for(dial, 10)

    def ppp_ready():
        routes = json.loads(call('/usr/sbin/ip', '-j', 'route', 'get', raw['site_ip'], output=True, timeout=2))
        return bool(routes) and routes[0].get('dev') == 'pppcorp'

    wait_for(ppp_ready, 20)
    call(SYSTEMCTL, 'start', 'squid.service')


def main():
    try:
        raw = load_request()
    except FileNotFoundError:
        return 0
    except (OSError, ValueError, KeyError):
        return 1
    revision = raw['revision']
    atomic_json(STATUS, {'revision': revision, 'state': 'connecting'}, 0o644)
    try:
        apply_new(raw)
    except (OSError, ValueError, subprocess.SubprocessError):
        try:
            call(SYSTEMCTL, 'stop', *DAEMONS)
        except (OSError, subprocess.SubprocessError):
            pass
        atomic_json(STATUS, {'revision': revision, 'state': 'failed'}, 0o644)
        return 1
    atomic_json(STATUS, {'revision': revision, 'state': 'connected'}, 0o644)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
