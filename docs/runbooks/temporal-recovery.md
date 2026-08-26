# Temporal recovery

## Symptoms

- `/ready` reports `temporal: unavailable` or `degraded` (no pollers).
- Paper daily schedule does not start child workflows.
- Worker healthcheck fails.

## Fail-closed behavior

If the worker is down, no new paper order is submitted. In-flight workflows
resume from Temporal history after the worker reconnects. Decision uniqueness
is `(deployment_id, as_of_session)` and broker `client_order_id` is stable.

## Operator steps

1. Confirm Temporal `tctl cluster health` / `/ready` temporal status.
2. Confirm the worker process is running and polling `TEMPORAL_TASK_QUEUE`.
3. Restart only the worker container; do not start a second worker on a
   different task queue.
4. If a workflow is stuck, inspect Temporal UI. Replay is safe: duplicate
   workflow IDs are rejected and submit is idempotent.
5. After recovery, check the session's decision and that `submit_call_count`
   equivalent (one broker order per session) held.

## Do not

- Do not reset Temporal namespaces in production to clear a stuck workflow.
- Do not change `paper-decision-{deployment}-{session}` workflow ID format.
