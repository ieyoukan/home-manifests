#!/usr/bin/env bash
set -euo pipefail
src=/opt/company-vpn-relay
files=/tmp/guest
printf 'devbox-homeapp\n' > /etc/hostname
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin homeapp-vpn
install -d -m 0755 /state /access /var/lib/company-vpn-state /etc/homeapp-vpn
if [[ -d /var/lib/tailscale ]]; then rmdir /var/lib/tailscale; fi
ln -s /state/tailscale /var/lib/tailscale
ln -s /state/panel /var/lib/homeapp-vpn
ln -s /access/access.conf /etc/homeapp-vpn/access.conf
printf 'LABEL=homeapp-state /state ext4 defaults,nodev,nosuid 0 2\nLABEL=homeapp-access /access ext4 ro,nodev,nosuid,noexec 0 0\n' >/etc/fstab
install -m 0644 "$files/eth0.network" /etc/systemd/network/20-homeapp.network
printf 'tun\nppp_generic\nppp_async\nl2tp_ppp\nxfrm_user\n' >/etc/modules-load.d/homeapp.conf
printf 'virtio_pci\nvirtio_blk\n' >>/etc/initramfs-tools/modules
update-initramfs -u
install -m 0755 "$src/ppp-ip-up" /etc/ppp/ip-up.d/90-company-relay
chmod 0755 "$src/homeapp/peer-dns.sh"
install -Dm0644 "$src/squid-override.conf" /etc/systemd/system/squid.service.d/company-relay.conf
install -Dm0644 "$src/xl2tpd-override.conf" /etc/systemd/system/xl2tpd.service.d/company-relay.conf
for unit in xl2tpd strongswan-starter; do
  install -Dm0644 "$src/homeapp/quiet.conf" "/etc/systemd/system/$unit.service.d/quiet-company-relay.conf"
done
# The only control HTTP path reaches the guest via QEMU's host-loopback forwarding.
sed -i '/iifname "pppcorp" drop/a\    ip saddr 10.0.2.2 ip daddr 10.0.2.15 tcp dport 8097 accept' "$src/relay.nft.example"
sed -i '/type=transport/a\    forceencaps=yes' "$src/ipsec.conf.example"
sed -e 's/PHONE_TAIL_V4/192.0.2.254/' -e 's/RELAY_TAIL_V4/192.0.2.253/' "$src/relay.nft.example" >/etc/nftables.conf
sed -e '/^StateDirectory/d' -e 's/127\.0\.0\.1:8097/10.0.2.15:8097/' "$src/homeapp/homeapp-vpn.service" >/etc/systemd/system/homeapp-vpn.service
install -m 0644 "$src/homeapp/company-vpn-apply.service" "$src/homeapp/company-vpn-apply.path" /etc/systemd/system/
install -m 0644 "$files"/*.service "$files"/*.timer /etc/systemd/system/
install -m 0755 "$files/tailnet.py" /usr/local/bin/homeapp-tailnet
for unit in tailscaled homeapp-vpn company-vpn-apply; do
  install -Dm0644 "$files/state.conf" "/etc/systemd/system/$unit.service.d/homeapp-state.conf"
done
systemctl disable squid strongswan-starter xl2tpd
systemctl enable systemd-networkd nftables tailscaled homeapp-vpn company-vpn-apply.path company-vpn-apply.service homeapp-tailnet.timer
