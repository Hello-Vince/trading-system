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
ready_body="$(curl --silent --show-error --fail "${api_url}/ready")"
test "$(printf '%s' "${ready_body}" | json_field postgres)" = "ok"
temporal_ready="$(printf '%s' "${ready_body}" | json_field temporal)"
test "${temporal_ready}" = "ok" -o "${temporal_ready}" = "degraded"
test "$(printf '%s' "${ready_body}" | json_field artifacts)" = "ok"
ops_metrics_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  "${api_url}/api/v1/ops/metrics")"
test "${ops_metrics_status}" = "401"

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

broker_status_response="$(curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/broker/status")"
test "$(printf '%s' "${broker_status_response}" | json_field trading_mode)" = "disabled"
test "$(printf '%s' "${broker_status_response}" | json_field availability)" = "disabled"
unauthenticated_broker_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  "${api_url}/api/v1/broker/status")"
test "${unauthenticated_broker_status}" = "401"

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
experiment_summary_path="$(mktemp)"
experiment_candidates_path="$(mktemp)"
experiment_manifest_path="$(mktemp)"
trap 'rm -f "${summary_path}" "${experiment_summary_path}" "${experiment_candidates_path}" "${experiment_manifest_path}"' EXIT
curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  -o "${summary_path}" \
  "${api_url}/api/v1/backtests/${backtest_id}/artifacts/summary.json"
python3 -c \
  'import json, sys; data=json.load(open(sys.argv[1])); required={"total_return", "cagr", "annualized_volatility", "sharpe", "max_drawdown", "turnover", "exposure", "trade_count", "ending_equity"}; assert {"strategy", "benchmark"} <= data.keys(); assert not required-data["strategy"].keys(); assert not required-data["benchmark"].keys(); print("smoke test passed: backtest={} ending_equity={:.2f}".format(sys.argv[2], data["strategy"]["ending_equity"]))' \
  "${summary_path}" "${backtest_id}"

experiment_payload="{\"dataset_id\":\"${dataset_id}\",\"strategy\":\"sma_trend_v1\",\"symbol\":\"SPY\",\"parameter_grid\":{\"short_windows\":[2,3],\"long_windows\":[4,5]},\"training_window\":{\"start_date\":\"2026-01-09\",\"end_date\":\"2026-01-13\"},\"test_window\":{\"start_date\":\"2026-01-14\",\"end_date\":\"2026-01-20\"},\"initial_cash\":100000,\"commission_bps\":0,\"slippage_bps\":5}"
experiment_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-experiment-v2' \
  -d "${experiment_payload}" \
  "${api_url}/api/v1/experiments")"
experiment_id="$(printf '%s' "${experiment_response}" | json_field resource_id)"
experiment_job_id="$(printf '%s' "${experiment_response}" | json_field job_id)"
poll_job "${access_token}" "${experiment_job_id}"
replayed_experiment_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-experiment-v2' \
  -d "${experiment_payload}" \
  "${api_url}/api/v1/experiments")"
test "$(printf '%s' "${replayed_experiment_response}" | json_field job_id)" = "${experiment_job_id}"

curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/experiments/${experiment_id}" \
  -o "${experiment_summary_path}"
python3 -c \
  'import json, sys; data=json.load(open(sys.argv[1])); candidates=data["candidates"]; assert data["state"] == "ready"; assert data["candidate_count"] == 4; assert len(candidates) == 4; assert sorted(item["training_rank"] for item in candidates) == [1,2,3,4]; assert sum(item["selected"] for item in candidates) == 1; assert sum(item["test_backtest_id"] is not None for item in candidates) == 1; assert all(item["training_backtest_id"] for item in candidates)' \
  "${experiment_summary_path}"

curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/experiments/${experiment_id}/artifacts/summary.json" \
  -o "${experiment_summary_path}"
curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/experiments/${experiment_id}/artifacts/candidates.parquet" \
  -o "${experiment_candidates_path}"
curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/experiments/${experiment_id}/artifacts/manifest.json" \
  -o "${experiment_manifest_path}"
test -s "${experiment_candidates_path}"
python3 -c \
  'import json, sys; summary=json.load(open(sys.argv[1])); manifest=json.load(open(sys.argv[2])); assert summary["candidate_count"] == 4; assert summary["winner"]["training_backtest_id"]; assert summary["winner"]["test_backtest_id"]; assert manifest["selection"]["holdout_policy"] == "winner_only"; assert len(manifest["component_backtests"]) == 4; print("smoke test passed: experiment={} winner={}".format(sys.argv[3], summary["winner"]["parameters"]))' \
  "${experiment_summary_path}" "${experiment_manifest_path}" "${experiment_id}"

wf_dataset_response="$(curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-wf-dataset-v1' \
  -F 'adjustment=raw' \
  -F 'file=@tests/fixtures/walk_forward_bars.csv;type=text/csv' \
  "${api_url}/api/v1/datasets/import")"
wf_dataset_id="$(printf '%s' "${wf_dataset_response}" | json_field resource_id)"
wf_dataset_job_id="$(printf '%s' "${wf_dataset_response}" | json_field job_id)"
poll_job "${access_token}" "${wf_dataset_job_id}"

wf_experiment_payload="{\"dataset_id\":\"${wf_dataset_id}\",\"strategy\":\"sma_trend_v1\",\"symbol\":\"SPY\",\"parameter_grid\":{\"short_windows\":[2,3],\"long_windows\":[4,5]},\"validation\":{\"mode\":\"walk_forward\",\"start_date\":\"2020-01-01\",\"end_date\":\"2022-12-31\",\"initial_training_years\":1,\"test_years\":1,\"step_years\":1,\"training_mode\":\"expanding\"},\"initial_cash\":100000,\"commission_bps\":0,\"slippage_bps\":5}"
wf_experiment_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-wf-experiment-v1' \
  -d "${wf_experiment_payload}" \
  "${api_url}/api/v1/experiments")"
wf_experiment_id="$(printf '%s' "${wf_experiment_response}" | json_field resource_id)"
wf_experiment_job_id="$(printf '%s' "${wf_experiment_response}" | json_field job_id)"
for _ in $(seq 1 120); do
  wf_job_response="$(curl --silent --show-error --fail \
    -H "Authorization: Bearer ${access_token}" \
    "${api_url}/api/v1/jobs/${wf_experiment_job_id}")"
  wf_state="$(printf '%s' "${wf_job_response}" | json_field state)"
  case "${wf_state}" in
    succeeded)
      break
      ;;
    failed|cancelled)
      printf 'walk-forward job %s ended in state %s\n' "${wf_experiment_job_id}" "${wf_state}" >&2
      printf '%s\n' "${wf_job_response}" >&2
      exit 1
      ;;
  esac
  sleep 1
done
test "${wf_state}" = "succeeded"
replayed_wf_experiment_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-wf-experiment-v1' \
  -d "${wf_experiment_payload}" \
  "${api_url}/api/v1/experiments")"
test "$(printf '%s' "${replayed_wf_experiment_response}" | json_field job_id)" = "${wf_experiment_job_id}"

wf_detail_path="$(mktemp)"
wf_summary_path="$(mktemp)"
wf_folds_path="$(mktemp)"
wf_equity_path="$(mktemp)"
wf_manifest_path="$(mktemp)"
trap 'rm -f "${summary_path}" "${experiment_summary_path}" "${experiment_candidates_path}" "${experiment_manifest_path}" "${wf_detail_path}" "${wf_summary_path}" "${wf_folds_path}" "${wf_equity_path}" "${wf_manifest_path}"' EXIT
curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/experiments/${wf_experiment_id}" \
  -o "${wf_detail_path}"
python3 -c \
  'import json, sys; data=json.load(open(sys.argv[1])); assert data["state"] == "ready"; assert data["validation_mode"] == "walk_forward"; assert data["fold_count"] == 2; assert len(data["folds"]) == 2; assert all(fold["winner_test_backtest_id"] for fold in data["folds"])' \
  "${wf_detail_path}"
curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/experiments/${wf_experiment_id}/artifacts/summary.json" \
  -o "${wf_summary_path}"
curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/experiments/${wf_experiment_id}/artifacts/folds.parquet" \
  -o "${wf_folds_path}"
curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/experiments/${wf_experiment_id}/artifacts/out_of_sample_equity.parquet" \
  -o "${wf_equity_path}"
curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/experiments/${wf_experiment_id}/artifacts/manifest.json" \
  -o "${wf_manifest_path}"
test -s "${wf_folds_path}"
test -s "${wf_equity_path}"
python3 -c \
  'import json, sys; summary=json.load(open(sys.argv[1])); manifest=json.load(open(sys.argv[2])); assert summary["fold_count"] == 2; assert "out_of_sample" in summary; assert manifest["schema_version"] == 2; print("smoke test passed: walk_forward={}".format(sys.argv[3]))' \
  "${wf_summary_path}" "${wf_manifest_path}" "${wf_experiment_id}"

fixed_release_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-release-fixed-v1' \
  -d "{\"experiment_id\":\"${experiment_id}\",\"fold_number\":1,\"candidate_ordinal\":0}" \
  "${api_url}/api/v1/strategy-releases")"
test "${fixed_release_status}" = "409"

release_payload="$(python3 -c \
  'import json, sys; detail=json.load(open(sys.argv[1])); fold=detail["folds"][0]; candidate=fold["candidates"][0]; print(json.dumps({"experiment_id": detail["id"], "fold_number": fold["fold_number"], "candidate_ordinal": candidate["ordinal"]}))' \
  "${wf_detail_path}")"
release_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-release-wf-v1' \
  -d "${release_payload}" \
  "${api_url}/api/v1/strategy-releases")"
release_id="$(printf '%s' "${release_response}" | json_field id)"
replayed_release_response="$(curl --silent --show-error --fail \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-release-wf-v1' \
  -d "${release_payload}" \
  "${api_url}/api/v1/strategy-releases")"
test "$(printf '%s' "${replayed_release_response}" | json_field id)" = "${release_id}"
release_conflict_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-release-wf-v1' \
  -d "{\"experiment_id\":\"${wf_experiment_id}\",\"fold_number\":2,\"candidate_ordinal\":0}" \
  "${api_url}/api/v1/strategy-releases")"
test "${release_conflict_status}" = "409"

unauthenticated_release_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  "${api_url}/api/v1/strategy-releases")"
test "${unauthenticated_release_status}" = "401"
missing_release_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/strategy-releases/00000000-0000-0000-0000-000000000000")"
test "${missing_release_status}" = "404"
unknown_release_artifact_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/strategy-releases/${release_id}/artifacts/summary.json")"
test "${unknown_release_artifact_status}" = "404"

approved_release_response="$(curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-release-approve-v1' \
  -X POST \
  "${api_url}/api/v1/strategy-releases/${release_id}/approve-for-paper")"
test "$(printf '%s' "${approved_release_response}" | json_field state)" = "approved_for_paper"
replayed_approve_response="$(curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-release-approve-v1' \
  -X POST \
  "${api_url}/api/v1/strategy-releases/${release_id}/approve-for-paper")"
test "$(printf '%s' "${replayed_approve_response}" | json_field state)" = "approved_for_paper"

paper_deployment_payload="{\"release_id\":\"${release_id}\"}"
create_paper_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-paper-deployment-v1' \
  -d "${paper_deployment_payload}" \
  "${api_url}/api/v1/paper-deployments")"
test "${create_paper_status}" = "409"
activate_paper_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H "Authorization: Bearer ${access_token}" \
  -X POST \
  "${api_url}/api/v1/paper-deployments/00000000-0000-0000-0000-000000000001/activate")"
test "${activate_paper_status}" = "409"
run_now_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H "Authorization: Bearer ${access_token}" \
  -X POST \
  "${api_url}/api/v1/paper-deployments/00000000-0000-0000-0000-000000000001/run-now")"
test "${run_now_status}" = "409"

release_manifest_path="$(mktemp)"
trap 'rm -f "${summary_path}" "${experiment_summary_path}" "${experiment_candidates_path}" "${experiment_manifest_path}" "${wf_detail_path}" "${wf_summary_path}" "${wf_folds_path}" "${wf_equity_path}" "${wf_manifest_path}" "${release_manifest_path}"' EXIT
curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  "${api_url}/api/v1/strategy-releases/${release_id}/artifacts/manifest.json" \
  -o "${release_manifest_path}"
python3 -c \
  'import json, sys; manifest=json.load(open(sys.argv[1])); assert manifest["schema_version"] == 1; assert manifest["strategy"] == "sma_trend_v1"; assert manifest["dataset_content_sha256"]; assert manifest["evidence"]["fold_number"] == 1; print("smoke test passed: release={}".format(sys.argv[2]))' \
  "${release_manifest_path}" "${release_id}"

retired_release_response="$(curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-release-retire-v1' \
  -X POST \
  "${api_url}/api/v1/strategy-releases/${release_id}/retire")"
test "$(printf '%s' "${retired_release_response}" | json_field state)" = "retired"
replayed_retire_response="$(curl --silent --show-error --fail \
  -H "Authorization: Bearer ${access_token}" \
  -H 'Idempotency-Key: smoke-release-retire-v1' \
  -X POST \
  "${api_url}/api/v1/strategy-releases/${release_id}/retire")"
test "$(printf '%s' "${replayed_retire_response}" | json_field state)" = "retired"
approve_after_retire_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  -H "Authorization: Bearer ${access_token}" \
  -X POST \
  "${api_url}/api/v1/strategy-releases/${release_id}/approve-for-paper")"
test "${approve_after_retire_status}" = "409"
