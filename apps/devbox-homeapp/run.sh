#!/usr/bin/env bash
set -euo pipefail
umask 077
cd /run/homeapp
if [[ ! -s /data/state.ext4 ]]; then
  truncate -s 512M /data/state.new
  mkfs.ext4 -q -F -L homeapp-state /data/state.new
  mv /data/state.new /data/state.ext4
fi
install -d -m 0700 seed
install -m 0600 /access/access.conf seed/access.conf
truncate -s 8M access.ext4
mkfs.ext4 -q -F -L homeapp-access -d seed access.ext4
rm -f seed/access.conf
qemu-system-x86_64 -machine q35,accel=tcg -cpu max -smp 1 -m 768 -nodefaults -no-reboot -display none \
  -serial stdio -monitor unix:/run/homeapp/qemu.monitor,server=on,wait=off \
  -netdev user,id=net,ipv6=off,hostfwd=tcp:127.0.0.1:8097-10.0.2.15:8097 \
  -device virtio-net-pci,netdev=net,romfile= -device virtio-rng-pci \
  -drive file=/appliance/root.ext4,format=raw,if=virtio,snapshot=on \
  -drive file=/data/state.ext4,format=raw,if=virtio \
  -drive file=access.ext4,format=raw,if=virtio,readonly=on \
  -kernel /appliance/vmlinuz -initrd /appliance/initrd \
  -append 'root=LABEL=homeapp-root rootwait rw console=ttyS0 panic=5 net.ifnames=0' &
vm=$!
shutdown() {
  printf 'system_powerdown\n' | timeout 1 socat - UNIX-CONNECT:/run/homeapp/qemu.monitor >/dev/null 2>&1 || true
  for _ in {1..25}; do kill -0 "$vm" 2>/dev/null || return; sleep 1; done
  kill "$vm" 2>/dev/null || true
}
trap shutdown TERM INT
wait "$vm" || rc=$?
wait "$vm" 2>/dev/null || true
exit "${rc:-0}"
