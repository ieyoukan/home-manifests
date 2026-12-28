#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
root=$PWD
[[ -f ./test-tailnet.sh ]] || { echo 'Missing isolated Tailscale setup' >&2; exit 1; }
[[ $EUID == 0 ]] || { echo 'Run as root on a disposable Ubuntu 24.04 VM.' >&2; exit 1; }
work=$(mktemp -d)
relay=relay-$$ phone=phone-$$ corp=corp-$$ wan=wan-$$
cleanup() {
  for ns in "$relay" "$phone" "$corp" "$wan"; do
    for pid in $(ip netns pids "$ns" 2>/dev/null); do kill "$pid" 2>/dev/null || true; done
    ip netns del "$ns" 2>/dev/null || true
  done
  rm -rf -- "$work"
}
trap cleanup EXIT
trap 'printf "Smoke test failed at line %s\n" "$LINENO" >&2' ERR
for ns in "$relay" "$phone" "$corp" "$wan"; do
  ip netns add "$ns"
  ip -n "$ns" link set lo up
done
r() { ip netns exec "$relay" "$@"; }
p() { ip netns exec "$phone" "$@"; }
link() {
  ip -n "$1" link add "$2" type veth peer name "$4" netns "$3"
  ip -n "$1" addr add "$5" dev "$2"
  ip -n "$3" addr add "$6" dev "$4"
  ip -n "$1" link set "$2" up
  ip -n "$3" link set "$4" up
}
link "$relay" uplink "$phone" mobile 198.51.100.1/30 198.51.100.2/30
link "$relay" pppcorp "$corp" peer 192.0.2.1/30 192.0.2.2/30
link "$relay" wan0 "$wan" internet 203.0.113.1/30 203.0.113.2/30
ip -n "$relay" route add default via 203.0.113.2
ip -n "$phone" route add default via 198.51.100.1
ip -n "$corp" addr add 192.0.2.80/32 dev lo
ip -n "$wan" addr add 192.0.2.80/32 dev lo
r sysctl -qw net.ipv4.ip_forward=1 # Exercise the firewall even if forwarding is enabled by mistake.
# shellcheck source=/dev/null
source "$root/test-tailnet.sh"
read -r relay_ip phone_ip < "$work/tailnet-ips"
p ip route get "$relay_ip" | grep -q 'dev tailscale0'
p ip route get 192.0.2.80 | grep -q 'dev mobile'
sed -e "s/RELAY_TAIL_V4/$relay_ip/g" -e "s/PHONE_TAIL_V4/$phone_ip/g" "$root/relay.nft.example" > "$work/relay.nft"
r nft -f "$work/relay.nft"
# Control plane and embedded DERP listen only on the test underlay.
r nft insert rule inet company_relay input iifname uplink ip saddr 198.51.100.2 tcp dport 8443 accept
# Both exits offer DNS at the same IP, but return different answers. The
# normal routing table still points to WAN until the PPP link hook below.
ip netns exec "$corp" /usr/bin/python3 "$root/homeapp/dns_fixture.py" 192.0.2.80 &
corp_dns=$!
ip netns exec "$wan" /usr/bin/python3 "$root/homeapp/dns_fixture.py" 203.0.113.80 &
for _ in {1..20}; do
  if ip netns exec "$corp" ss -Hlun 'sport = :53' | grep -q . &&
     ip netns exec "$wan" ss -Hlun 'sport = :53' | grep -q .; then break; fi
  sleep 0.1
done
r env PYTHONPATH="$root/homeapp" /usr/bin/python3 - <<'PY'
import dns.message
import dns.query
from company_dns import resolve_company

domain = 'portal.internal.example.invalid'
ambient = dns.query.udp(dns.message.make_query(domain + '.', 'A'), '192.0.2.80', timeout=3)
assert ambient.answer[0][0].address == '203.0.113.80'
assert resolve_company(domain, ['192.0.2.80']) == ['192.0.2.80']
PY
echo 'PASS: same domain resolves through the company-only DNS path, not the normal WAN path'
mkdir "$work/ppp"
cp "$root/squid.hosts.example" "$work/ppp/company-relay.hosts"
# $1 and $2 belong to the shell in the private mount namespace.
# shellcheck disable=SC2016
r unshare -m --propagation private bash -ec 'mount --bind "$1" /etc/squid; PPP_IFACE=pppcorp PPP_IPPARAM=company-relay "$2"' _ "$work/ppp" "$root/ppp-ip-up"
r ip route get 192.0.2.80 | grep -q 'dev pppcorp'
r ip route get 203.0.113.2 | grep -q 'dev wan0'
# The same HTTPS IP listens on both exits; differing bodies identify the actual exit.
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$work/key.pem" -out "$work/cert.pem" \
  -subj /CN=web.example.invalid -addext subjectAltName=DNS:web.example.invalid,IP:192.0.2.80 -days 1 >/dev/null 2>&1
mkdir "$work/corp" "$work/wan"
printf 'corp-exit\n' > "$work/corp/index.html"
printf 'wan-exit\n' > "$work/wan/index.html"
for side in corp wan; do
  ns=$corp; [[ $side != wan ]] || ns=$wan
  (cd "$work/$side"; exec ip netns exec "$ns" openssl s_server -quiet -accept 192.0.2.80:443 \
    -cert "$work/cert.pem" -key "$work/key.pem" -WWW) > "$work/$side.log" 2>&1 &
done
sed -e "s|/etc/squid/company-relay.hosts|$work/hosts|" \
    -e "s/RELAY_TAIL_V4/$relay_ip/g" -e "s/PHONE_TAIL_V4/$phone_ip/g" \
    -e "s|^cache_log /dev/null$|cache_log $work/cache.log|" "$root/squid.conf.example" > "$work/squid.conf"
cp "$root/squid.hosts.example" "$work/hosts"
chmod 755 "$work" # Squid workers must be able to read the hosts mapping.
install -o proxy -m 0600 /dev/null "$work/cache.log"
install -d -o proxy -m 0755 "$work/run"
printf 'pid_filename %s/run/squid.pid\n' "$work" >> "$work/squid.conf"
r squid -k parse -f "$work/squid.conf" > "$work/parse.log" 2>&1 || { cat "$work/parse.log"; exit 1; }
r squid --foreground -d1 -f "$work/squid.conf" > "$work/squid.log" 2>&1 &
for _ in {1..30}; do
  if r ss -Hltn 'sport = :3128' | grep -q .; then break; fi
  sleep 0.5
done
r ss -Hltn 'sport = :3128' | grep -q . || {
  r ss -ltn
  cat "$work/squid.log" "$work/cache.log"
  exit 1
}
request() {
  p curl --noproxy '' --proxy "http://$relay_ip:3128" --cacert "$work/cert.pem" --max-time 8 -fsS "$@"
}
if ! request -v https://web.example.invalid/index.html | grep -qx corp-exit; then
  ip -n "$phone" -s link show tailscale0
  ip -n "$relay" -s link show tailscale0
  r ss -nt 'sport = :3128'
  r nft list table inet company_relay
  cat "$work/squid.log" "$work/cache.log" "$work/corp.log"
  exit 1
fi
[[ $(p curl --max-time 3 -sS -o /dev/null -w '%{http_connect}' --noproxy '' \
  --proxy "http://$relay_ip:3128" https://other.example.invalid 2>/dev/null) == 403 ]]
[[ $(p curl --max-time 3 -sS -o /dev/null -w '%{http_connect}' --noproxy '' \
  --proxy "http://$relay_ip:3128" https://192.0.2.80 2>/dev/null) == 403 ]]
if p curl --noproxy '*' --max-time 2 -fsS http://198.51.100.1:3128 2>/dev/null; then
  echo 'Proxy reachable outside Tailscale' >&2; exit 1
fi
# Remove the company route. The VM itself can reach the fake WAN origin, but the proxy must not.
ip -n "$relay" route del 192.0.2.80/32
r curl --max-time 3 -fsS --noproxy '*' --cacert "$work/cert.pem" \
  --resolve web.example.invalid:443:192.0.2.80 https://web.example.invalid/index.html | grep -qx wan-exit
denied() { r nft list chain inet company_relay output | awk '/proxy egress denied/ {print $6}'; }
before=$(denied)
if request https://web.example.invalid/index.html 2>/dev/null; then
  echo 'Proxy fell back to WAN' >&2; exit 1
fi
[[ $(denied) -gt $before ]]
kill "$corp_dns"
wait "$corp_dns" 2>/dev/null || true
r env PYTHONPATH="$root/homeapp" /usr/bin/python3 - <<'PY'
from company_dns import CompanyDNSError, resolve_company

try:
    resolve_company('portal.internal.example.invalid', ['192.0.2.80'])
except CompanyDNSError:
    pass
else:
    raise SystemExit('VPN DNS failure incorrectly fell back to WAN')
PY
echo 'PASS: company DNS failure does not fall back to WAN'
ip -n "$relay" route add 192.0.2.80/32 dev pppcorp
r env PYTHONPATH="$root/homeapp" /usr/bin/python3 - "$root" "$relay_ip" "$phone_ip" "$work" <<'PY'
from pathlib import Path
import sys
from settings import render

root, relay, phone, work = sys.argv[1:]
output = render(dict(vpn_ip='203.0.113.5', ike_id='', site='192.0.2.80', phone_ip=phone,
                     account='fixture-user', password='fixture-password', psk='fixture-example'),
                relay, Path(root), site_ip='192.0.2.80')
path = Path(work)
(path / 'hosts').write_text(output['company-relay.hosts'])
(path / 'squid.conf').write_text(output['squid.conf'].replace('/etc/squid/company-relay.hosts', str(path / 'hosts'))
                                .replace('cache_log /dev/null', f'cache_log {path}/cache.log')
                                + f'pid_filename {path}/run/squid.pid\n')
PY
r squid -k reconfigure -f "$work/squid.conf"
for _ in {1..20}; do
  if request https://192.0.2.80/index.html 2>/dev/null | grep -qx corp-exit; then break; fi
  sleep 0.25
done
request https://192.0.2.80/index.html | grep -qx corp-exit
[[ $(p curl --max-time 3 -sS -o /dev/null -w '%{http_connect}' --noproxy '' \
  --proxy "http://$relay_ip:3128" https://web.example.invalid 2>/dev/null) == 403 ]]
echo 'PASS: literal IPv4 reaches only the configured HTTPS target without company DNS'
echo 'PASS: Tailscale node-to-node, no subnet/exit route, company-only TLS path, proxy ACL and WAN fail-closed'
