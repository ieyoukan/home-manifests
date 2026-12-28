FROM ubuntu:24.04 AS guest
ENV DEBIAN_FRONTEND=noninteractive
RUN printf '#!/bin/sh\nexit 101\n' >/usr/sbin/policy-rc.d && chmod 0755 /usr/sbin/policy-rc.d \
    && apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    && curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg -o /usr/share/keyrings/tailscale-archive-keyring.gpg \
    && curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.tailscale-keyring.list -o /etc/apt/sources.list.d/tailscale.list \
    && apt-get update && apt-get install -y --no-install-recommends linux-image-generic initramfs-tools systemd systemd-sysv dbus udev kmod iproute2 nftables \
       tailscale squid strongswan-starter xl2tpd ppp python3-flask python3-jwt python3-cryptography python3-dnspython gunicorn \
    && apt-get clean && rm -rf /var/lib/apt/lists/*
COPY docs/company-vpn-relay/ /opt/company-vpn-relay/
COPY apps/devbox-homeapp/guest/ /tmp/guest/
RUN bash /tmp/guest/prepare.sh && rm -rf /tmp/guest

FROM ubuntu:24.04 AS disks
RUN apt-get update && apt-get install -y --no-install-recommends e2fsprogs && rm -rf /var/lib/apt/lists/*
COPY --from=guest / /guest/
RUN mkdir /out && cp /guest/boot/vmlinuz-* /out/vmlinuz && cp /guest/boot/initrd.img-* /out/initrd \
    && rm -rf /guest/boot/* \
    && printf 'nameserver 10.0.2.3\n' > /guest/etc/resolv.conf \
    && truncate -s 1800M /out/root.ext4 \
    && mkfs.ext4 -q -F -L homeapp-root -d /guest /out/root.ext4 \
    && chmod 0644 /out/vmlinuz /out/initrd /out/root.ext4

FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends qemu-system-x86 e2fsprogs curl socat \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o 1000 -g 1000 -m 0700 /data /run/homeapp
COPY --from=disks /out/ /appliance/
COPY apps/devbox-homeapp/run.sh /usr/local/bin/homeapp-run
USER 1000:1000
ENTRYPOINT ["/bin/bash", "/usr/local/bin/homeapp-run"]
