#!/usr/bin/env bash
# Run only in a disposable Linux VM with iproute2, nftables, Python and curl.
set -euo pipefail
root=$(cd -- "$(dirname -- "$0")" && pwd)
work=$(mktemp -d)
relay=exit-r-$$ peer=exit-p-$$ corp=exit-c-$$ wan=exit-w-$$
cleanup() {
  for ns in "$relay" "$peer" "$corp" "$wan"; do
    for pid in $(ip netns pids "$ns" 2>/dev/null); do kill "$pid" 2>/dev/null || true; done
    ip netns del "$ns" 2>/dev/null || true
  done
  rm -rf "$work"
}
trap cleanup EXIT
for ns in "$relay" "$peer" "$corp" "$wan"; do
  ip netns add "$ns"
  ip -n "$ns" link set lo up
done
r() { ip netns exec "$relay" "$@"; }
p() { ip netns exec "$peer" "$@"; }
link() {
  ip -n "$relay" link add "$1" type veth peer name side netns "$2"
  ip -n "$relay" addr add "$3" dev "$1"
  ip -n "$2" addr add "$4" dev side
  ip -n "$relay" link set "$1" up
  ip -n "$2" link set side up
}
link tailscale0 "$peer" 100.64.0.1/24 100.64.0.2/24
link pppcorp "$corp" 192.0.2.1/30 192.0.2.2/30
link eth0 "$wan" 198.51.100.1/30 198.51.100.2/30
ip -n "$peer" addr add 100.64.0.3/24 dev side
ip -n "$peer" addr add fd7a:115c:a1e0::2/64 dev side nodad
ip -n "$relay" addr add fd7a:115c:a1e0::1/64 dev tailscale0 nodad
ip -n "$wan" addr add 2001:db8::80/128 dev lo nodad
ip -n "$peer" -6 route add default via fd7a:115c:a1e0::1
ip -n "$relay" -6 route add default dev eth0
ip -n "$relay" route add default via 198.51.100.2
ip -n "$wan" route add 100.64.0.0/24 via 198.51.100.1
ip -n "$peer" route add default via 100.64.0.1
for side in corp wan; do
  ns=$corp; [[ $side == corp ]] || ns=$wan
  ip -n "$ns" addr add 203.0.113.80/32 dev lo
  mkdir "$work/$side"
  printf '%s\n' "$side" > "$work/$side/index.html"
  ip netns exec "$ns" python3 -m http.server --bind 203.0.113.80 --directory "$work/$side" 8080 &
done
get() { "$@" curl --noproxy '*' --max-time 2 -fsS http://203.0.113.80:8080/; }
for _ in {1..20}; do
  if get r 2>/dev/null | grep -qx wan; then break; fi
  sleep 0.1
done
get r | grep -qx wan
r bash "$root/exit-guard.sh" 100.64.0.2
r ip -4 route get 203.0.113.80 from 100.64.0.2 iif tailscale0 | grep -q 'dev pppcorp'
get p | grep -qx corp
get r | grep -qx wan
if p curl --noproxy '*' --interface 100.64.0.3 --max-time 2 -fsS http://203.0.113.80:8080/; then
  echo 'unexpected forwarding for another peer' >&2; exit 1
fi
if r ip -6 route get 2001:db8::80 from fd7a:115c:a1e0::2 iif tailscale0; then
  echo 'unexpected IPv6 route from the peer' >&2; exit 1
fi
ip -n "$relay" link del pppcorp
get r | grep -qx wan
if get p; then echo 'exit traffic fell back to WAN' >&2; exit 1; fi
printf 'PASS: only the approved peer exits through the company path; WAN and IPv6 fallback blocked\n'
