import ipaddress
import json
import os
import re
import tempfile
from pathlib import Path

INPUT = Path('/var/lib/homeapp-vpn/settings.json')
STATUS = Path('/var/lib/company-vpn-state/status.json')
FIELDS = ('vpn_ip', 'ike_id', 'site', 'phone_ip', 'account', 'password', 'psk')
SECRETS = ('account', 'password', 'psk')
TAILNET = ipaddress.ip_network('100.64.0.0/10')
LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', re.I | re.ASCII)


def ipv4(value):
    address = ipaddress.IPv4Address(value)
    if address.is_unspecified or address.is_loopback or address.is_link_local or address.is_multicast or address.is_reserved:
        raise ValueError('unsupported IPv4')
    return str(address)


def hostname(value):
    labels = value.split('.')
    if len(value) > 253 or len(labels) < 2 or not all(LABEL.fullmatch(label) for label in labels) or all(x.isdigit() for x in labels):
        raise ValueError('invalid host name')
    return value.lower()


def validate(raw):
    if not isinstance(raw, dict) or any(not isinstance(raw.get(k), str) for k in FIELDS):
        raise ValueError('incomplete settings')
    out = {key: raw[key] for key in FIELDS}
    for key in ('vpn_ip', 'phone_ip'):
        out[key] = ipv4(out[key])
    if ipaddress.ip_address(out['phone_ip']) not in TAILNET:
        raise ValueError('conflicting addresses')
    out['site'] = hostname(out['site'])
    ike = out['ike_id'] or out['vpn_ip']
    out['ike_id'] = '@' + hostname(ike[1:]) if ike.startswith('@') else ipv4(ike)
    for key in SECRETS:
        s = out[key]
        # Both daemons accept simple quoted strings, but their escaping formats differ.
        if not re.fullmatch(r'[ -~]{1,240}', s) or not s.strip() or '"' in s or '\\' in s:
            raise ValueError('unsupported credential characters')
    if out['account'] == '*' or out['password'].startswith('@/'):
        raise ValueError('unsupported PPP credential')
    return out


def atomic_write(path, text, mode=0o600):
    fd, name = tempfile.mkstemp(prefix='.replace-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def atomic_json(path, data, mode=0o600):
    atomic_write(path, json.dumps(data) + '\n', mode)


def render(cfg, relay, folder, site_ip=None):
    c = validate(cfg)
    relay = ipv4(relay)
    if ipaddress.ip_address(relay) not in TAILNET or relay in (c['vpn_ip'], c['phone_ip']):
        raise ValueError('invalid relay address')
    if site_ip is not None:
        site_ip = ipv4(site_ip)
        if site_ip in (c['vpn_ip'], '10.0.2.2', '10.0.2.15') or ipaddress.ip_address(site_ip) in TAILNET:
            raise ValueError('target IP conflicts with relay networking')

    def template(name, replacements):
        result = (folder / (name + '.example')).read_text()
        for marker, value in replacements.items():
            result = result.replace(marker, value)
        return result

    tail_ips = {'PHONE_TAIL_V4': c['phone_ip'], 'RELAY_TAIL_V4': relay}
    nft = template('relay.nft', {'192.0.2.80': site_ip or '192.0.2.80', **tail_ips})
    if site_ip is None:
        nft = '\n'.join(line for line in nft.splitlines() if 'ip daddr $site4 tcp dport 443' not in line) + '\n'
    result = {
        'relay.nft': nft,
        'ipsec.conf': template('ipsec.conf', {'right=\n': f"right={c['vpn_ip']}\n", 'rightid=\n': f"rightid={c['ike_id']}\n"}),
        'ipsec.secrets': ': PSK "{}"\n'.format(c['psk']),
        'xl2tpd.conf': template('xl2tpd.conf', {'lns =\n': f"lns = {c['vpn_ip']}\n"}),
        'company-relay': template('ppp.options', {}) + (
            'name "{}"\nhide-password\nnolog\nusepeerdns\n'
            'ip-up-script /opt/company-vpn-relay/homeapp/peer-dns.sh\nip-down-script /bin/true\n'
        ).format(c['account']),
        'chap-secrets': '"{}" company-relay "{}" *\n'.format(c['account'], c['password']),
    }
    if site_ip is not None:
        result['squid.conf'] = template('squid.conf', {'web.example.invalid': c['site'], **tail_ips})
        result['company-relay.hosts'] = f"{site_ip} {c['site']}\n"
    return result
