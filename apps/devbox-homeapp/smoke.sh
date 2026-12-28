#!/usr/bin/env bash
set -euo pipefail
image=${1:?image required}
name=homeapp-smoke-$$
data=$name-data
access=$(mktemp -d)
trap 'docker rm -f "$name" >/dev/null 2>&1 || true; docker volume rm "$data" >/dev/null 2>&1 || true; rm -rf "$access"' EXIT
# No production token or Access assertion is present in the image or fixture.
printf 'HOMEAPP_ACCESS_AUD=%064d\nHOMEAPP_OWNER_EMAIL=operator@example.invalid\n' 0 > "$access/access.conf"
chmod 755 "$access"
chmod 644 "$access/access.conf"
docker volume create "$data" >/dev/null
boot() {
  docker run -d --name "$name" --cap-drop=ALL --security-opt=no-new-privileges \
    --mount "source=$data,target=/data" --mount "type=bind,source=$access,target=/access,readonly" "$image" >/dev/null
  for _ in {1..90}; do
    if docker exec "$name" sh -c 'test "$(curl -s --max-time 2 -H "Host: homeapp.youkan.uk" -o /dev/null -w "%{http_code}" http://127.0.0.1:8097/vpn/)" = 403'; then return; fi
    if [[ $(docker inspect -f '{{.State.Running}}' "$name") != true ]]; then break; fi
    sleep 2
  done
  docker logs "$name" >&2
  exit 1
}
boot
docker exec "$name" test -s /data/state.ext4
docker stop -t 35 "$name" >/dev/null
docker rm "$name" >/dev/null
boot
echo 'PASS: nonprivileged guest boot, persisted state disk, anonymous HTTP rejected by live panel'
