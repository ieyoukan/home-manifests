#!/bin/sh
set -eu
# Invoked directly by pppd so distro hooks do not replace /etc/resolv.conf.
[ "${1:-}" = pppcorp ] && [ "${6:-}" = company-relay ] || exit 0
umask 077
file=$(mktemp /run/company-relay-dns.XXXXXX)
trap 'rm -f -- "$file"' EXIT
printf '%s\n' "${DNS1:-}" "${DNS2:-}" > "$file"
mv -f -- "$file" /run/company-relay-peer-dns
