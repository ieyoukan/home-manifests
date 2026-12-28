#!/usr/bin/env bash
# Sourced by test.sh after the network namespaces have been created.
# shellcheck disable=SC2154
start_tailnet() {
  local side uid relay_ip phone_ip
  local control=https://198.51.100.1:8443
  openssl req -x509 -newkey rsa:2048 -nodes -keyout "$work/control.key" -out "$work/control.crt" \
    -subj /CN=relay-test.invalid -addext subjectAltName=IP:198.51.100.1 -days 1 >/dev/null 2>&1
  cat > "$work/headscale.yaml" <<EOF
server_url: $control
listen_addr: 198.51.100.1:8443
noise:
  private_key_path: $work/noise.key
prefixes:
  v4: 100.64.0.0/10
  v6: fd7a:115c:a1e0::/48
  allocation: sequential
derp:
  server:
    enabled: true
    region_id: 999
    region_code: smoke
    region_name: Smoke
    stun_listen_addr: '198.51.100.1:3478'
    ipv4: 198.51.100.1
    private_key_path: $work/derp.key
    automatically_add_embedded_derp_region: true
  urls: []
  paths: []
  auto_update_enabled: false
disable_check_updates: true
database:
  type: sqlite
  sqlite:
    path: $work/headscale.sqlite
tls_cert_path: $work/control.crt
tls_key_path: $work/control.key
dns:
  magic_dns: false
  override_local_dns: false
unix_socket: $work/headscale.sock
EOF
  hs() { r headscale --config "$work/headscale.yaml" "$@"; }
  hs serve > "$work/headscale.log" 2>&1 &
  for _ in {1..30}; do [[ ! -S "$work/headscale.sock" ]] || break; sleep 0.5; done
  [[ -S "$work/headscale.sock" ]] || { echo 'Test-only Headscale did not start' >&2; return 1; }
  uid=$(hs users create smoke --output json | jq -er '.id')
  (umask 077; hs preauthkeys create --user "$uid" --reusable --ephemeral --expiration 5m --output json \
    | jq -er '.key' > "$work/enroll")
  for side in r p; do
    "$side" env SSL_CERT_FILE="$work/control.crt" TS_NO_LOGS_NO_SUPPORT=true tailscaled \
      --socket="$work/$side.sock" --state="$work/$side.state" --port=41641 > "$work/$side.tailscaled.log" 2>&1 &
  done
  for _ in {1..30}; do [[ ! -S "$work/r.sock" || ! -S "$work/p.sock" ]] || break; sleep 0.5; done
  for side in r p; do
    "$side" tailscale --socket="$work/$side.sock" up --timeout=25s --login-server="$control" \
      --auth-key="file:$work/enroll" --hostname="smoke-$side" --accept-routes=false \
      --accept-dns=false --netfilter-mode=off
  done
  rm -f -- "$work/enroll"
  relay_ip=$(r tailscale --socket="$work/r.sock" ip -4)
  phone_ip=$(p tailscale --socket="$work/p.sock" ip -4)
  printf '%s %s\n' "$relay_ip" "$phone_ip" > "$work/tailnet-ips"
  p tailscale --socket="$work/p.sock" ping --c=3 --until-direct=false --timeout=6s "$relay_ip"
}
start_tailnet
