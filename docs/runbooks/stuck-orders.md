# Stuck orders

## Symptoms

- `reconciliation_status=unresolved_order`.
- Alert `failed_reconciliation`.
- Broker order status remains `submitted`, `partially_filled`, or `unknown`.

## Fail-closed behavior

A new paper order is blocked until every system-owned order is terminal and
local state matches the broker.

## Operator steps

1. `POST /api/v1/paper-deployments/{id}/reconcile`.
2. Read the latest broker order and `broker_order_events`.
3. If the broker shows a live order, wait for a fill/cancel or engage the kill
   switch (which requests cancel of open system-owned orders and does **not**
   flatten).
4. Re-run reconcile until `clean` or an explicit `position_drift` remains.

## Do not

- Do not submit a second SPY order for the same session.
- Do not delete `order_intents` or `broker_orders` rows.
