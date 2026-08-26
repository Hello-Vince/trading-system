# Position drift

## Symptoms

- `reconciliation_status=position_drift`.
- Alert `position_drift`.
- `expected_qty` differs from the broker SPY position.

## Fail-closed behavior

Drift blocks activation and blocks new orders until an operator reconciles or
an explicit emergency flatten is confirmed in paper mode.

## Operator steps

1. Reconcile the deployment.
2. Compare `expected_qty`, broker positions, and fills.
3. If fills were missed locally, another reconcile after terminal broker state
   should restore `clean`.
4. If the account was changed outside the system, pause the deployment and use
   the paper-only emergency flatten preview/confirm path, or accept the broker
   quantity by documenting a new expected baseline only after a human review.

## Do not

- Do not assume a submitted market order filled completely.
- Do not automatically liquidate from the kill switch.
