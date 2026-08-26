# Stale data

## Symptoms

- Alerts of kind `stale_data`.
- Decisions with `no_trade_reason` `stale_data` or `missing_bars`.
- Ops metrics `stale_data_count` increases.

## Fail-closed behavior

Missing or stale completed daily bars produce a no-trade. The strategy never
uses a partial session close.

## Operator steps

1. Inspect the decision manifest under
   `owners/{owner}/paper-deployments/{id}/sessions/{date}/manifest.json`.
2. Confirm the release dataset hash still matches the immutable dataset.
3. If market-data credentials are configured, retry `run-now` after the prior
   session is fully published.
4. If the dataset itself is wrong, import a new dataset and create a **new**
   strategy release. Do not mutate the existing release.

## Do not

- Do not widen freshness limits to force a trade.
- Do not backfill bars into an existing dataset prefix.
