#!/usr/bin/env bash
set -euo pipefail
k=(kubectl -n home-browser)

usage() {
  printf 'Usage: bash %s start | request JOB [JSON] | stop JOB\n' "$0" >&2
  exit 2
}

case ${1:-} in
  start)
    [[ $# == 1 ]] || usage
    job="browser-$(date +%s)-${RANDOM}${RANDOM}"
    "${k[@]}" create job "$job" --from=cronjob/home-browser >&2
    trap '"${k[@]}" --request-timeout=8s delete job "$job" --ignore-not-found --wait=false >&2' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    "${k[@]}" wait pod -l "batch.kubernetes.io/job-name=$job" --for=create --for=condition=Ready --timeout=150s >&2
    trap - EXIT INT TERM
    printf '%s\n' "$job"
    ;;
  request|stop)
    [[ $# -ge 2 && $2 =~ ^browser-[0-9]+-[0-9]+$ ]] || usage
    job=$2
    if [[ $1 == stop ]]; then
      [[ $# == 2 ]] || usage
      "${k[@]}" --request-timeout=15s delete job "$job" --ignore-not-found --wait=false >&2
    else
      case $# in
        2) "${k[@]}" exec -i "job/$job" -- python3 /app/browser.py request ;;
        3) printf '%s\n' "$3" | "${k[@]}" exec -i "job/$job" -- python3 /app/browser.py request ;;
        *) usage ;;
      esac
    fi
    ;;
  *) usage ;;
esac
