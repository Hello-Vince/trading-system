#!/usr/bin/env bash
set -euo pipefail

: "${OWNER_EMAIL:?Set OWNER_EMAIL for the bootstrapped owner}"
: "${OWNER_PASSWORD:?Set OWNER_PASSWORD for the bootstrapped owner}"

api_url="${API_URL:-http://localhost:8000}"
start_date="${ALPACA_SMOKE_START_DATE:-2025-01-01}"
end_date="${ALPACA_SMOKE_END_DATE:-2025-12-31}"

json_field() {
  python3 -c 'import json, sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"
}

poll_job() {
  local token="$1" job_id="$2" response state
  for _ in $(seq 1 180); do
    response="$(curl --silent --show-error --fail \
      -H "Authorization: Bearer ${token}" \
      "${api_url}/api/v1/jobs/${job_id}")"
    state="$(printf '%s' "${response}" | json_field state)"
    case "${state}" in
      succeeded) return 0 ;;
      failed|cancelled)
        printf '%s\n' "${response}" >&2
        return 1
        ;;
    esac
    sleep 2
  done
  return 1
}

auth_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -d "{\"email\":\"${OWNER_EMAIL}\",\"password\":\"${OWNER_PASSWORD}\"}" \
  "${api_url}/api/v1/auth/token")"
access_token="$(printf '%s' "${auth_response}" | json_field access_token)"

dataset_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -d "{\"symbols\":[\"SPY\"],\"start_date\":\"${start_date}\",\"end_date\":\"${end_date}\",\"feed\":\"iex\",\"adjustment\":\"all\"}" \
  "${api_url}/api/v1/datasets/alpaca")"
dataset_id="$(printf '%s' "${dataset_response}" | json_field resource_id)"
poll_job "${access_token}" "$(printf '%s' "${dataset_response}" | json_field job_id)"

backtest_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -d "{\"dataset_id\":\"${dataset_id}\"}" \
  "${api_url}/api/v1/backtests")"
backtest_id="$(printf '%s' "${backtest_response}" | json_field resource_id)"
poll_job "${access_token}" "$(printf '%s' "${backtest_response}" | json_field job_id)"

curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/backtests/${backtest_id}/artifacts/summary.json" >/dev/null
printf 'Alpaca smoke test passed: dataset=%s backtest=%s\n' \
  "${dataset_id}" "${backtest_id}"
