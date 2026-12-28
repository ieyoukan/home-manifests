#!/usr/bin/env bash
# Lab only: install in an isolated relay namespace, never on the k3s host.
set -euo pipefail
[[ $# == 1 && $1 =~ ^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}$ ]] || exit 2

# Install the guard before enabling forwarding or changing routing. Older
# conntrack entries are not exempt: both directions must cross the PPP link.
nft -f - <<EOF
table inet company_exit
flush table inet company_exit
table inet company_exit {
  chain forward {
    type filter hook forward priority -10; policy drop;
    iifname "tailscale0" oifname "pppcorp" ip saddr $1 accept
    iifname "pppcorp" oifname "tailscale0" ip daddr $1 ct state established,related accept
  }
  chain postrouting {
    type nat hook postrouting priority srcnat - 10; policy accept;
    iifname "tailscale0" oifname "pppcorp" ip saddr $1 masquerade
  }
}
EOF

# The high-metric blackhole remains after PPP disappears; other ingress and
# the VM's own control-plane sockets keep their existing routing.
ip -4 route replace blackhole default table 488 metric 32767
ip -4 route replace default dev pppcorp table 488 metric 10
ip -4 rule add pref 1000 iif tailscale0 lookup 488
ip -6 rule add pref 1000 iif tailscale0 prohibit
sysctl -qw net.ipv4.ip_forward=1
