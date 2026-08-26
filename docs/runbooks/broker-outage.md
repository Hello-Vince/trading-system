# Broker outage

## Symptoms

- `GET /ready` reports `broker: unavailable` and overall `status: degraded`.
- `GET /api/v1/ops/alerts` includes `broker_outage`.
- Daily decisions persist `no_trade_reason=broker_unavailable`.
- Ops metrics show broker error codes such as `timeout` or `provider_error`.

## Fail-closed behavior

The paper workflow does not submit a new order. Uncertain broker state is a
recorded no-trade.

## Operator steps

1. Confirm `TRADING_MODE=paper` and that paper credentials are present in the
   runtime environment (not in git).
2. Check `GET /api/v1/broker/status` for a coded `unavailable_code`.
3. Leave deployments paused or paused-by-kill-switch until the broker answers
   `get_clock` successfully.
4. After connectivity returns, `POST /api/v1/paper-deployments/{id}/reconcile`
   and confirm `reconciliation_status=clean`.
5. Resume only an `approved_for_paper` deployment with clean reconciliation.

## Do not

- Do not submit a manual market order outside this service to "catch up".
- Do not paste Alpaca secrets into logs, tickets, or chat.
- Do not enable live trading.
