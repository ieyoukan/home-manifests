import json
import os
import pwd
import re
import stat
import subprocess
import time
from pathlib import Path

from company_dns import PEER_DNS, CompanyDNSError, resolve_company
from settings import INPUT, STATUS, atomic_json, atomic_write, is_ipv4_literal, render, validate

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


def install(rendered):
    for key, text in rendered.items():
        filename, mode = CONFIG[key]
        atomic_write(Path(filename), text, mode)


def load_firewall():
    call('/usr/sbin/nft', '-c', '-f', '/etc/nftables.conf')
    call('/usr/sbin/nft', '-f', '/etc/nftables.conf')


def prepare(raw):
    cfg = validate(raw)
    vpn_ip = cfg['vpn_ip']
    if not is_ipv4_literal(vpn_ip):
        # Both VPN daemons must use the same endpoint even if DNS has multiple A records.
        addresses = call('/usr/bin/getent', 'ahostsv4', vpn_ip, output=True, timeout=8).split()
        if not addresses:
            raise ValueError('no VPN endpoint IPv4')
        vpn_ip = addresses[0]
    relay_ip = wait_for(lambda: call('/usr/bin/tailscale', 'ip', '-4', output=True, timeout=2).strip(), 15)
    rendered = render(cfg, relay_ip, TEMPLATES, vpn_ip=vpn_ip)
    literal = cfg['site'] if is_ipv4_literal(cfg['site']) else None
    site_config = render(cfg, relay_ip, TEMPLATES, literal, vpn_ip=vpn_ip) if literal else None
    return cfg, relay_ip, vpn_ip, rendered, site_config


def apply_new(cfg, relay_ip, vpn_ip, rendered, site_config):
    call(SYSTEMCTL, 'stop', *DAEMONS)
    PEER_DNS.unlink(missing_ok=True)
    install(rendered)
    load_firewall()
    call(SYSTEMCTL, 'start', 'strongswan-starter.service', 'xl2tpd.service')
    # The daemon's systemd unit can be active before the IKE control socket is ready.
    wait_for(lambda: call('/usr/sbin/ipsec', 'status', output=True, timeout=3) is not None, 5)
    call('/usr/sbin/ipsec', 'up', 'company-relay', timeout=35)
    wait_for(dial, 10)

    wait_for(PEER_DNS.is_file, 20)

    if site_config is not None:
        site_ip = cfg['site']
    else:
        try:
            candidates = resolve_company(cfg['site'], PEER_DNS.read_text().splitlines())
        except (OSError, subprocess.SubprocessError) as exc:
            raise CompanyDNSError('Company DNS unavailable') from exc
        for site_ip in candidates:
            try:
                site_config = render(cfg, relay_ip, TEMPLATES, site_ip, vpn_ip=vpn_ip)
            except ValueError:
                continue
            break
        else:
            raise CompanyDNSError('No usable company site address')

    call('/usr/sbin/ip', '-4', 'route', 'replace', f'{site_ip}/32', 'dev', 'pppcorp')
    routes = json.loads(call('/usr/sbin/ip', '-j', 'route', 'get', site_ip, output=True, timeout=2))
    if not routes or routes[0].get('dev') != 'pppcorp':
        raise ValueError('Target address has no company route')
    install({key: site_config[key] for key in ('relay.nft', 'squid.conf', 'company-relay.hosts')})
    call('/usr/sbin/squid', '-k', 'parse')
    load_firewall()
    call(SYSTEMCTL, 'start', 'squid.service')
    return site_ip


def main():
    try:
        raw = load_request()
    except FileNotFoundError:
        return 0
    except (OSError, ValueError, KeyError):
        return 1
    revision = raw['revision']
    atomic_json(STATUS, {'revision': revision, 'state': 'connecting'}, 0o644)
    prepared = None
    try:
        prepared = prepare(raw)
        site_ip = apply_new(*prepared)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        if prepared is not None:
            try:
                call(SYSTEMCTL, 'stop', *DAEMONS)
            except (OSError, subprocess.SubprocessError):
                pass
        state = 'dns_failed' if isinstance(exc, CompanyDNSError) else 'failed'
        atomic_json(STATUS, {'revision': revision, 'state': state}, 0o644)
        return 1
    atomic_json(STATUS, {'revision': revision, 'state': 'connected', 'site_ip': site_ip}, 0o644)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
