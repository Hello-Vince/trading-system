# Trading System Development Roadmap

Last reviewed: 2026-08-25

## Purpose

This document is the execution guide for evolving the current research service
into a safe, automatic, daily SPY trading system. It is written for a coding
agent such as Cursor as well as for human reviewers.

Complete one milestone at a time. A milestone is complete only after its code,
migration, tests, documentation, and smoke verification pass. Do not combine
milestones merely because adjacent work looks convenient.

This roadmap is engineering guidance, not investment advice. A successful
backtest or paper-trading run does not establish that a strategy will be
profitable.

## Current baseline

The baseline at commit `573ad39` provides:

- Authenticated, single-owner REST APIs.
- Immutable daily US-equity datasets imported from files or Alpaca.
- A reproducible SPY long/cash SMA backtester with next-open execution costs.
- Fixed training/holdout parameter experiments.
- Expanding walk-forward validation with stitched out-of-sample results.
- PostgreSQL metadata, Temporal workflows, and S3-compatible artifacts.
- Cancellation, idempotency, strict typing, coverage enforcement, and local
  credential-free smoke tests.

It deliberately has no deployable strategy configuration, broker trading
adapter, order-management system, automatic schedule, portfolio reconciliation,
or live-trading path.

## Target v1 boundary

The first automatic system remains intentionally narrow:

- One owner and one Alpaca account.
- SPY only.
- Daily completed bars and one decision per market session.
- Long or cash only, with fractional shares where the broker permits them.
- No leverage, short selling, options, crypto, intraday strategy, or multi-asset
  portfolio optimization.
- Paper trading is the default and must work unattended before live trading can
  be enabled.
- Uncertain data, broker state, or risk state always produces **no new order**.

The intended flow is:

```mermaid
flowchart LR
    E[Walk-forward evidence] --> R[Immutable strategy release]
    R --> D[Paper deployment]
    D --> S[Daily signal decision]
    S --> K[Pre-trade risk checks]
    K --> I[Idempotent order intent]
    I --> B[Alpaca paper order]
    B --> C[Broker reconciliation]
    C --> A[Audit, metrics, and alerts]
```

## Instructions for Cursor

For every milestone:

1. Pull the latest default branch and create a dedicated feature branch.
2. Open Cursor Plan Mode and provide only the next incomplete milestone.
3. Tell Cursor to inspect the repository and this roadmap before proposing code.
4. Review its plan for backward compatibility, idempotency, failure recovery,
   ownership boundaries, and migration safety.
5. Build the approved plan with a strong coding model.
6. Do not allow Cursor to begin the next milestone in the same change set.
7. Review the diff before committing. Never commit credentials or `.env` files.
8. Mark a milestone complete in this document only after every acceptance gate
   passes.

Every Cursor implementation request should end with:

```text
Preserve all existing API behavior unless this milestone explicitly adds an
additive interface. Keep domain logic independent of FastAPI, SQLAlchemy,
Temporal, and Alpaca SDK models. All external writes must be idempotent and
recoverable after retries or process restarts. Never add a live order path while
implementing a paper-trading milestone.

Run and fix all failures from:

uv sync --all-groups
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
docker compose --profile test run --rm test
./scripts/smoke-local.sh

Also run migration upgrade and downgrade verification for every schema change.
Report changed APIs, migrations, state transitions, safety behavior, and exact
verification results. Do not commit or push unless explicitly requested.
```

## Roadmap

| Milestone | Deliverable | Required before |
| --- | --- | --- |
| 1 | Immutable strategy releases | Any broker order work |
| 2 | Read-only Alpaca paper adapter | Order management |
| 3 | Manual paper order and reconciliation vertical slice | Automation |
| 4 | Automatic daily paper workflow | Unattended paper operation |
| 5 | Risk engine and kill switch | Extended paper operation |
| 6 | Operational readiness and recovery | Certification |
| 7 | Multi-strategy research expansion | Optional before initial SMA certification |
| 8 | Paper/shadow certification | Any live pilot |
| 9 | Explicitly gated small live pilot | Broader production use |

## Milestone 1 — Immutable strategy releases

Status: **Not started**

### Objective

Create the controlled boundary between research evidence and an executable
configuration. Nothing downstream may trade directly from an experiment or an
arbitrary API parameter dictionary.

### Implementation contract

- Add an immutable `StrategyRelease` resource owned by the current user.
- A release snapshots strategy name/version, validated parameters, symbol,
  supporting ready experiment, chosen fold/candidate evidence, dataset content
  hash, software version, execution assumptions, and creation time.
- Creating a release requires an explicit human choice of candidate evidence;
  the service must not silently promote the highest historical return.
- Use states `draft`, `approved_for_paper`, and `retired`. State transitions are
  audited; release contents never mutate.
- Approval requires a ready walk-forward experiment and verifies that the chosen
  parameters occurred in that experiment. Retirement is irreversible.
- Add authenticated create, list, detail, approve-for-paper, and retire APIs with
  idempotency on mutating requests.
- Add a release manifest artifact suitable for reproducing its research inputs.
- Do not add broker calls or a live approval state.

### Acceptance gate

- A paper deployment can reference only an `approved_for_paper` release.
- Changed or missing experiment evidence is rejected.
- Repeated requests cannot duplicate a release or audit transition.
- Ownership, invalid transitions, migration downgrade, and artifact authorization
  are tested.

### Cursor request

```text
Implement Milestone 1, “Immutable strategy releases,” from
docs/DEVELOPMENT_ROADMAP.md. First inspect the current experiment schemas,
walk-forward fold persistence, backtest manifests, job idempotency, ownership
checks, and artifact storage. Produce a decision-complete Plan Mode proposal,
then implement only this milestone and satisfy its acceptance gate. Do not add a
broker client, deployment scheduler, order model, or live-trading setting.
```

## Milestone 2 — Read-only Alpaca paper adapter

Status: **Not started**

### Objective

Establish a normalized, testable view of the paper brokerage account without
granting the application any order-writing capability.

### Implementation contract

- Add domain DTOs and a `BrokerGateway` read protocol for account status, market
  clock/calendar, SPY asset metadata, positions, and orders.
- Implement an Alpaca adapter with the installed `alpaca-py` package and
  `TradingClient(..., paper=True)`. Do not expose Alpaca SDK models outside the
  infrastructure layer.
- Use dedicated paper-trading credentials rather than reusing market-data
  configuration. Add `TRADING_MODE=disabled|paper`, defaulting to `disabled`.
- Reject startup configurations that enable paper mode without paper credentials.
- Add an authenticated broker-status endpoint that returns normalized data and a
  clear unavailable state without leaking credentials or raw provider errors.
- Provide a fake broker for deterministic unit and integration tests.
- Do not add submit, replace, cancel, close-position, or live-client methods.

Alpaca currently separates paper and live behavior through the `paper` setting on
`TradingClient`; Cursor must re-check the current official
[Alpaca-py TradingClient documentation](https://alpaca.markets/sdks/python/api_reference/trading/trading-client.html)
before implementation.

### Acceptance gate

- With trading disabled, no trading client is constructed and status reports the
  disabled state.
- Paper account, SPY tradability, clock, positions, and orders normalize correctly.
- Authentication failures, timeouts, malformed provider responses, and rate limits
  fail closed and are covered without network-dependent default tests.

### Cursor request

```text
Implement Milestone 2, “Read-only Alpaca paper adapter,” from
docs/DEVELOPMENT_ROADMAP.md. Inspect current settings, the Alpaca market-data
adapter, dependency injection, error handling, and test conventions. Confirm the
current alpaca-py TradingClient API from official documentation. Implement only
read operations and prove that no order-writing broker method is reachable.
```

## Milestone 3 — Manual paper order and reconciliation vertical slice

Status: **Not started**

### Objective

Create a persistent order-management system that can manually move an approved
release toward its SPY target in the paper account and recover safely from
retries.

### Implementation contract

- Persist `PaperDeployment`, `TradingDecision`, `OrderIntent`, `BrokerOrder`, and
  append-only `BrokerOrderEvent` records with explicit state machines.
- A deployment references one approved release and is `paused` by default.
- Generate a decision from the latest completed daily bar and the exact released
  strategy code. Store input dataset hash, as-of session, signal, observed broker
  position, target position, and proposed delta.
- Provide a preview endpoint with no broker writes and a separate authenticated
  submit endpoint requiring the decision ID.
- Submit SPY regular-session paper market orders only. Derive a stable broker
  client order identifier from deployment, session, symbol, and decision so a
  retry cannot create a second economic order.
- Persist intent before calling the broker. On ambiguous timeouts, reconcile by
  client order identifier before attempting another submission.
- Reconcile local state with broker orders, fills, and positions. Never assume a
  submitted order filled completely.
- Keep the deployment manual; do not add a schedule or automatic submission.

The adapter may use Alpaca order and position operations documented in the
[official trading SDK guide](https://alpaca.markets/sdks/python/trading.html), but
the domain state machine remains provider-independent.

### Acceptance gate

- Preview never writes to Alpaca.
- Replaying submission after success, timeout, or worker restart produces at most
  one broker order.
- Rejected, cancelled, partially filled, filled, and unknown orders reconcile to
  explicit local states.
- Provider position drift is reported and blocks a new order until reconciled.
- All tests use the fake broker by default; real paper tests are opt-in.

### Cursor request

```text
Implement Milestone 3, “Manual paper order and reconciliation vertical slice,”
from docs/DEVELOPMENT_ROADMAP.md. Begin in Plan Mode by defining the database and
broker order state machines, idempotency key, timeout recovery, and reconciliation
algorithm. Implement only manual paper preview, explicit submission, and
reconciliation. Do not add Temporal schedules, automatic submission, live mode,
shorting, leverage, or symbols other than SPY.
```

## Milestone 4 — Automatic daily paper workflow

Status: **Not started**

### Objective

Run the released SPY strategy once per eligible market session without human
submission while retaining an auditable no-trade decision on every skipped run.

### Implementation contract

- Add activate and pause transitions for paper deployments. Activation is allowed
  only when the release remains approved and broker reconciliation is clean.
- Use a Temporal Schedule to start one daily decision workflow on weekdays in
  `America/New_York`. Query the broker clock/calendar and exit safely on market
  holidays or closed sessions.
- Execute shortly after the regular session opens so the workflow uses the last
  completed daily bar and preserves the current next-session execution model.
- Use `(deployment_id, market_session)` as the unique decision key. Manual retry,
  schedule overlap, or worker restart must resolve to the same decision.
- Workflow stages are: reconcile broker state, refresh/validate data, calculate
  target, run risk checks, persist intent, submit if needed, then reconcile order.
- Missing or stale bars, unresolved orders, position drift, closed market, paused
  deployment, or unavailable broker produces a recorded no-trade outcome.
- Add manual “run now” for paper testing, but route it through the same workflow.
- Do not add live credentials or live scheduling.

### Acceptance gate

- At most one economic decision and one order exist per deployment/session.
- No-trade reasons are queryable and included in audit artifacts.
- DST changes, holidays, late starts, overlapping workflow starts, cancellation,
  and replay are tested.
- The fake broker end-to-end test covers long-to-cash, cash-to-long, and no-change
  sessions.

### Cursor request

```text
Implement Milestone 4, “Automatic daily paper workflow,” from
docs/DEVELOPMENT_ROADMAP.md. Inspect the current Temporal job patterns and the
manual paper state machine before planning. Use one scheduled workflow path for
scheduled and manual runs, enforce one decision per deployment/session, and make
every uncertainty a persisted no-trade result. Implement paper mode only.
```

## Milestone 5 — Risk engine and kill switch

Status: **Not started**

### Objective

Make risk authorization an independent prerequisite for every order rather than
an assumption embedded in strategy code.

### Implementation contract

- Add immutable versioned `RiskPolicy` records attached to deployments.
- Enforce SPY-only, long/cash-only, maximum position notional, maximum order
  notional, maximum percentage of account equity, buying-power sufficiency,
  maximum daily turnover, data freshness, market-session validity, and no
  unresolved order or position drift.
- Store every rule result in a `RiskEvaluation`; a missing or failed rule denies
  the order.
- Add a global persisted kill switch, defaulting to engaged in new environments.
- Engaging the kill switch pauses deployments and requests cancellation of open
  system-owned orders. It does not liquidate positions automatically.
- Provide a separate emergency-flatten preview and explicitly confirmed action,
  available only in paper mode at this milestone.
- Risk denials, kill-switch changes, cancellation attempts, and flatten attempts
  are append-only audit events.

### Acceptance gate

- No broker submission code path can bypass a successful persisted risk evaluation.
- Concurrent kill-switch and submission operations cannot allow an order after
  the switch is engaged.
- Boundary values, stale data, insufficient buying power, open-order uncertainty,
  broker outage, and emergency-action confirmation are tested.

### Cursor request

```text
Implement Milestone 5, “Risk engine and kill switch,” from
docs/DEVELOPMENT_ROADMAP.md. In Plan Mode, trace every existing broker-write path
and design one mandatory authorization boundary. Implement versioned policies,
persisted rule outcomes, a fail-closed global kill switch, and paper-only
emergency controls. Do not add live trading.
```

## Milestone 6 — Operational readiness and recovery

Status: **Not started**

### Objective

Make unattended paper operation observable, recoverable, and safe across service
outages and restarts.

### Implementation contract

- Add structured identifiers across API, Temporal, decision, intent, broker order,
  and reconciliation logs.
- Add health/readiness checks for database, Temporal, artifact storage, market
  data, and broker connectivity without exposing secrets.
- Record operational metrics for workflow outcomes, no-trade reasons, stale data,
  broker latency/errors, submissions, fills, slippage, drift, and reconciliation
  age.
- Add an alert-sink protocol with a log sink by default and an optional webhook;
  delivery failure must not change trading state.
- Validate production settings: non-default secrets, TLS-enabled external
  services, explicit trading mode, and separate paper/live credentials.
- Add runbooks for broker outage, stale data, stuck orders, position drift, kill
  switch, database restore, artifact restore, and Temporal recovery.
- Add backup/restore verification scripts that use disposable local resources and
  never delete named production data.

### Acceptance gate

- A restart during every workflow stage recovers without duplicate orders.
- Backup/restore and disaster-recovery drills are documented and tested locally.
- Expected alerts fire for stale data, broker outage, failed reconciliation,
  position drift, and kill-switch engagement.
- Secrets are absent from logs, API responses, artifacts, and test snapshots.

### Cursor request

```text
Implement Milestone 6, “Operational readiness and recovery,” from
docs/DEVELOPMENT_ROADMAP.md. Inspect current logging, settings, readiness,
Temporal retries, S3 storage, and Docker services. Plan observability and recovery
around the existing paper workflow without altering strategy behavior. Add safe
local recovery tests and operator runbooks; do not add live trading.
```

## Milestone 7 — Multi-strategy research expansion

Status: **Not started**

### Objective

Compare a small set of explainable SPY daily strategies through the same
walk-forward evidence process without weakening the execution safety boundary.

### Implementation contract

- Keep the existing SMA request fully backward compatible.
- Generalize experiment candidates through a discriminated, versioned strategy
  specification rather than unvalidated dictionaries.
- Add no more than two new long/cash strategies initially:
  `donchian_trend_v1` and `rsi_mean_reversion_v1`.
- Define warmup, parameter bounds, stateful signal behavior, and no-lookahead tests
  for each strategy. All signals continue to execute at the next session.
- Support fixed and walk-forward comparison using identical costs and ranking
  rules, with strategy identity included in tie-breaking and manifests.
- Apply the existing total-run limit across all algorithms and parameters.
- Strategy releases remain explicit human choices backed by completed evidence;
  no experiment automatically replaces an active deployment.

### Acceptance gate

- Future prices cannot change past targets for any strategy.
- Existing SMA experiment IDs, requests, artifacts, and releases remain readable.
- Cross-strategy ranking, idempotency, fold persistence, run limits, and manifests
  are tested.
- No new strategy can bypass release approval, risk evaluation, or paper workflow.

### Cursor request

```text
Implement Milestone 7, “Multi-strategy research expansion,” from
docs/DEVELOPMENT_ROADMAP.md. First inspect the Strategy protocol, registry,
experiment schemas, walk-forward persistence, release manifests, and paper target
generation. Plan a backward-compatible discriminated strategy specification, then
add only Donchian trend and RSI mean reversion with strict no-lookahead tests. Do
not change broker or risk behavior.
```

## Milestone 8 — Paper and shadow certification

Status: **Not started**

### Objective

Produce objective operational evidence that the automatic system behaves as
designed before any live capability exists.

### Implementation contract

- Add a certification report for a deployment and date range.
- Report scheduled sessions, completed decisions, no-trade reasons, expected versus
  submitted deltas, duplicate attempts, fills, partial fills, rejected orders,
  realized slippage, position drift, reconciliation latency, risk denials, outages,
  and kill-switch drills.
- Compare paper decisions against an independently regenerated strategy target for
  the same immutable inputs.
- Require at least 30 eligible paper sessions by default; make the threshold
  configurable but record it in the report.
- Certification passes only with zero duplicate economic orders, zero unexplained
  position drift, complete reconciliation, no unresolved critical alerts, and
  successful kill-switch and restart-recovery drills.
- Passing certification creates evidence only. It must not enable live trading.

### Acceptance gate

- Reports are reproducible artifacts with dataset hashes, release/risk versions,
  broker-order identifiers, and software version.
- Missing data is a failed or incomplete certification, never silently omitted.
- Deterministic fixture scenarios cover both passing and failing reports.

### Cursor request

```text
Implement Milestone 8, “Paper and shadow certification,” from
docs/DEVELOPMENT_ROADMAP.md. Treat certification as reproducible evidence, not an
automatic permission change. Inspect deployment decisions, risk evaluations,
broker events, reconciliation, alerts, and artifacts. Implement the report and
strict pass/incomplete/fail rules without adding live credentials or order paths.
```

## Milestone 9 — Explicitly gated small live pilot

Status: **Blocked until Milestones 1–6 and 8 pass**

### Objective

Reuse the certified paper architecture for a deliberately limited live pilot
without allowing an accidental or automatic environment switch.

### Implementation contract

- Re-check current Alpaca Trading API and regulatory/account requirements before
  implementation. Paper and live use different credentials and endpoints.
- Add `TRADING_MODE=live` only in production and only when a separate
  `ALLOW_LIVE_TRADING` startup acknowledgement is present. Never infer live mode
  from credentials.
- Use separate live credentials and prevent paper credentials from passing live
  startup validation.
- Add `approved_for_live` as an explicit human-audited release transition requiring
  a passing, current certification report and an explicit maximum live notional.
- Require a time-limited activation confirmation for a live deployment. Paper
  deployments never convert in place; create a distinct live deployment.
- Preserve the same decision, risk, intent, idempotency, reconciliation, audit,
  alerting, and kill-switch paths. Only the broker adapter mode changes.
- Start with SPY, long/cash, one deployment, and the configured notional ceiling.
- Add live dry-run mode that executes the complete workflow but blocks the final
  broker write.
- Document pause, cancel-open-orders, and explicitly confirmed flatten procedures.

### Acceptance gate

- Live mode is impossible under default, development, test, or paper configuration.
- No automated process can approve a release for live trading or raise its notional
  ceiling.
- Environment-switch, credential-mix-up, dry-run, duplicate-prevention, kill-switch,
  outage, and recovery tests pass before any real order test.
- A human reviews the complete certification and live dry-run artifacts before
  enabling the pilot.

### Cursor request

```text
Do not implement Milestone 9 unless docs/DEVELOPMENT_ROADMAP.md shows Milestones
1–6 and 8 complete and the user explicitly authorizes live-trading development.
If authorized, begin with a Plan Mode safety review of every broker-write path,
current official Alpaca live API documentation, certification evidence, settings,
risk limits, and kill switch. Implement a distinct, capped, dry-run-first live
deployment path with no automatic promotion from paper.
```

## Definition of an automatic trading system

For this project, “automatic” does not mean merely sending an order. The system is
automatic only when it can repeatedly:

1. Identify the correct market session.
2. Verify completed and fresh input data.
3. Reproduce the approved strategy decision.
4. Reconcile the broker account and outstanding orders.
5. Deny unsafe or uncertain actions.
6. Persist an idempotent order intent before submission.
7. Track the actual broker order through terminal state.
8. Reconcile fills and positions after restarts or outages.
9. Alert an operator and remain safe when dependencies fail.
10. Provide complete evidence explaining every trade and no-trade decision.

Until Milestones 1–6 are complete, the project should be described as a trading
research service rather than an automatic trading system. Until Milestone 8 is
complete, it should not be considered ready for a live pilot.
