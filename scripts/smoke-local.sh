#!/usr/bin/env bash
set -euo pipefail

api_url="${API_URL:-http://localhost:8000}"
owner_email="${SMOKE_OWNER_EMAIL:-owner@example.com}"
owner_password="${SMOKE_OWNER_PASSWORD:-correct-horse-battery-staple}"
bootstrap_token="${BOOTSTRAP_TOKEN:-development-bootstrap-token}"

json_field() {
  python3 -c 'import json, sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"
}

poll_job() {
  local access_token="$1"
  local job_id="$2"
  local response state
  for _ in $(seq 1 60); do
    response="$(curl --silent --show-error --fail \
      -H "Authorization: Bearer ${access_token}" \
      "${api_url}/api/v1/jobs/${job_id}")"
    state="$(printf '%s' "${response}" | json_field state)"
    case "${state}" in
      succeeded)
        return 0
        ;;
      failed|cancelled)
        printf 'job %s ended in state %s\n' "${job_id}" "${state}" >&2
        printf '%s\n' "${response}" >&2
        return 1
        ;;
    esac
    sleep 1
  done
  printf 'job %s did not complete within 60 seconds\n' "${job_id}" >&2
  return 1
}

docker compose up --detach --build

for _ in $(seq 1 60); do
  if curl --silent --fail "${api_url}/ready" >/dev/null; then
    break
  fi
  sleep 1
done
curl --silent --show-error --fail "${api_url}/live" >/dev/null
curl --silent --show-error --fail "${api_url}/ready" >/dev/null

login_payload="{\"email\":\"${owner_email}\",\"password\":\"${owner_password}\"}"
if ! auth_response="$(curl --silent --fail \
  -H 'Content-Type: application/json' \
  -d "${login_payload}" \
  "${api_url}/api/v1/auth/token")"; then
  auth_response="$(curl --silent --show-error --fail \
    -H 'Content-Type: application/json' \
    -H "X-Bootstrap-Token: ${bootstrap_token}" \
    -d "${login_payload}" \
    "${api_url}/api/v1/auth/bootstrap")"
fi
access_token="$(printf '%s' "${auth_response}" | json_field access_token)"
refresh_token="$(printf '%s' "${auth_response}" | json_field refresh_token)"

curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/auth/me" >/dev/null

refresh_payload="{\"refresh_token\":\"${refresh_token}\"}"
rotated_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -d "${refresh_payload}" \
  "${api_url}/api/v1/auth/refresh")"
access_token="$(printf '%s' "${rotated_response}" | json_field access_token)"
rotated_refresh_token="$(printf '%s' "${rotated_response}" | json_field refresh_token)"
old_refresh_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H 'Content-Type: application/json' \
  -d "${refresh_payload}" \
  "${api_url}/api/v1/auth/refresh")"
test "${old_refresh_status}" = "401"
curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -d "{\"refresh_token\":\"${rotated_refresh_token}\"}" \
  -X POST \
  "${api_url}/api/v1/auth/logout" >/dev/null
revoked_refresh_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H 'Content-Type: application/json' \
  -d "{\"refresh_token\":\"${rotated_refresh_token}\"}" \
  "${api_url}/api/v1/auth/refresh")"
test "${revoked_refresh_status}" = "401"

unauthenticated_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  "${api_url}/api/v1/datasets")"
test "${unauthenticated_status}" = "401"

second_bootstrap_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H 'Content-Type: application/json' \
  -H "X-Bootstrap-Token: ${bootstrap_token}" \
  -d "${login_payload}" \
  "${api_url}/api/v1/auth/bootstrap")"
test "${second_bootstrap_status}" = "409"

dataset_response="$(curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-dataset-v1' \
  -F 'adjustment=raw' \
  -F 'file=@tests/fixtures/sample_bars.csv;type=text/csv' \
  "${api_url}/api/v1/datasets/import")"
dataset_id="$(printf '%s' "${dataset_response}" | json_field resource_id)"
dataset_job_id="$(printf '%s' "${dataset_response}" | json_field job_id)"
poll_job "${access_token}" "${dataset_job_id}"
replayed_dataset_response="$(curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-dataset-v1' \
  -F 'adjustment=raw' \
  -F 'file=@tests/fixtures/sample_bars.csv;type=text/csv' \
  "${api_url}/api/v1/datasets/import")"
test "$(printf '%s' "${replayed_dataset_response}" | json_field job_id)" = "${dataset_job_id}"
dataset_conflict_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-dataset-v1' \
  -F 'adjustment=all' \
  -F 'file=@tests/fixtures/sample_bars.csv;type=text/csv' \
  "${api_url}/api/v1/datasets/import")"
test "${dataset_conflict_status}" = "409"

backtest_payload="{\"dataset_id\":\"${dataset_id}\",\"strategy\":\"sma_trend_v1\",\"parameters\":{\"symbol\":\"SPY\",\"short_window\":3,\"long_window\":5},\"initial_cash\":100000,\"commission_bps\":0,\"slippage_bps\":5}"
backtest_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-backtest-v1' \
  -d "${backtest_payload}" \
  "${api_url}/api/v1/backtests")"
backtest_id="$(printf '%s' "${backtest_response}" | json_field resource_id)"
backtest_job_id="$(printf '%s' "${backtest_response}" | json_field job_id)"
poll_job "${access_token}" "${backtest_job_id}"
replayed_backtest_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-backtest-v1' \
  -d "${backtest_payload}" \
  "${api_url}/api/v1/backtests")"
test "$(printf '%s' "${replayed_backtest_response}" | json_field job_id)" = "${backtest_job_id}"

summary_path="$(mktemp)"
trap 'rm -f "${summary_path}"' EXIT
curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  -o "${summary_path}" \
  "${api_url}/api/v1/backtests/${backtest_id}/artifacts/summary.json"
python3 -c \
  'import json, sys; data=json.load(open(sys.argv[1])); required={"total_return", "cagr", "annualized_volatility", "sharpe", "max_drawdown", "turnover", "exposure", "trade_count", "ending_equity"}; assert {"strategy", "benchmark"} <= data.keys(); assert not required-data["strategy"].keys(); assert not required-data["benchmark"].keys(); print("smoke test passed: backtest={} ending_equity={:.2f}".format(sys.argv[2], data["strategy"]["ending_equity"]))' \
  "${summary_path}" "${backtest_id}"
