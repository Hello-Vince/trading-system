# Kill switch

## Symptoms

- `GET /api/v1/kill-switch` reports `engaged: true`.
- Alert `kill_switch_engaged`.
- Active deployments are paused. Daily runs record `kill_switch_engaged`.

## Fail-closed behavior

Engaging the switch pauses deployments and requests cancellation of open
system-owned orders. It does not flatten positions.

## Operator steps

1. Confirm the engagement was intentional via kill-switch events.
2. Reconcile each deployment.
3. Cancel remaining open orders if the broker still shows them.
4. Disengage only after broker connectivity is healthy and drift is resolved.
5. Activate deployments one at a time.

## Do not

- Do not disengage to "let the schedule catch up" during an outage.
- Do not treat kill-switch engagement as a flatten.
