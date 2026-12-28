#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[[ $EUID == 0 && $# == 1 && $1 == --dedicated-vm ]] || {
  echo 'Run as root on the new dedicated Ubuntu VM console: bash install.sh --dedicated-vm' >&2; exit 2;
}
systemd-detect-virt --vm >/dev/null
[[ ! -e /opt/company-vpn-relay && ! -e /etc/systemd/system/homeapp-vpn.service ]]
tailscale ip -4 >/dev/null

# Install a closed firewall before the Squid package can start its default listener.
apt-get install -y nftables
sed -e 's/PHONE_TAIL_V4/192.0.2.254/' -e 's/RELAY_TAIL_V4/192.0.2.253/' ../relay.nft.example >/etc/nftables.conf
nft -c -f /etc/nftables.conf
systemctl enable --now nftables
nft -f /etc/nftables.conf
apt-get install -y strongswan-starter xl2tpd ppp squid python3-flask python3-jwt python3-cryptography python3-dnspython gunicorn
systemctl disable --now squid xl2tpd strongswan-starter
id homeapp-vpn >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin homeapp-vpn
install -d -m 0700 /etc/homeapp-vpn
install -d -m 0755 /var/lib/company-vpn-state /opt/company-vpn-relay/homeapp/templates
install -m 0644 ../*.example /opt/company-vpn-relay/
install -m 0644 settings.py panel.py apply.py company_dns.py /opt/company-vpn-relay/homeapp/
install -m 0755 peer-dns.sh /opt/company-vpn-relay/homeapp/
install -m 0644 templates/panel.html /opt/company-vpn-relay/homeapp/templates/
install -m 0755 ../ppp-ip-up /etc/ppp/ip-up.d/90-company-relay
install -Dm0644 ../squid-override.conf /etc/systemd/system/squid.service.d/company-relay.conf
install -Dm0644 ../xl2tpd-override.conf /etc/systemd/system/xl2tpd.service.d/company-relay.conf
for unit in xl2tpd strongswan-starter; do
  install -Dm0644 quiet.conf "/etc/systemd/system/$unit.service.d/quiet-company-relay.conf"
done
install -m 0644 homeapp-vpn.service homeapp-tunnel.service company-vpn-apply.service company-vpn-apply.path /etc/systemd/system/
if [[ ! -e /etc/homeapp-vpn/access.conf ]]; then
  install -m 0600 access.conf.example /etc/homeapp-vpn/access.conf
fi
systemctl daemon-reload
systemctl enable company-vpn-apply.service homeapp-vpn.service
systemctl enable --now company-vpn-apply.path
systemctl start homeapp-vpn.service
