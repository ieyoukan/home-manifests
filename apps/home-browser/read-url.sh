#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 || -z $1 || ${#1} -gt 8192 || $1 == *[[:cntrl:]]* ]]; then
  printf 'Usage: bash %s <public HTTPS URL>\n' "$0" >&2
  exit 2
fi

k=(kubectl -n home-browser)
job="read-$(date +%s)-${RANDOM}${RANDOM}"
"${k[@]}" create job "$job" --from=cronjob/home-browser >&2
cleanup() {
  "${k[@]}" --request-timeout=8s delete job "$job" --ignore-not-found --wait=false >&2
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"${k[@]}" wait pod -l "batch.kubernetes.io/job-name=$job" --for=create --for=condition=Ready --timeout=150s >&2
printf '%s\n' "$1" | "${k[@]}" exec -i "job/$job" -- python3 /app/read_page.py
