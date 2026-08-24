from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from trading_system.worker.activities import (
        execute_backtest,
        ingest_dataset,
        mark_job_failed,
    )
    from trading_system.worker.contracts import JobFailureInput, JobWorkflowInput


_RETRY_POLICY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2,
    maximum_interval=timedelta(minutes=1),
    maximum_attempts=5,
    non_retryable_error_types=["ValueError", "InvalidMarketData"],
)


@workflow.defn
class DatasetWorkflow:
    @workflow.run
    async def run(self, input: JobWorkflowInput) -> dict[str, Any]:
        try:
            return await workflow.execute_activity(
                ingest_dataset,
                input,
                start_to_close_timeout=timedelta(minutes=15),
                heartbeat_timeout=timedelta(minutes=1),
                retry_policy=_RETRY_POLICY,
            )
        except ActivityError as exc:
            await workflow.execute_activity(
                mark_job_failed,
                JobFailureInput(job_id=input.job_id, message=str(exc.cause or exc)),
                start_to_close_timeout=timedelta(seconds=30),
            )
            raise


@workflow.defn
class BacktestWorkflow:
    @workflow.run
    async def run(self, input: JobWorkflowInput) -> dict[str, Any]:
        try:
            return await workflow.execute_activity(
                execute_backtest,
                input,
                start_to_close_timeout=timedelta(minutes=30),
                heartbeat_timeout=timedelta(minutes=1),
                retry_policy=_RETRY_POLICY,
            )
        except ActivityError as exc:
            await workflow.execute_activity(
                mark_job_failed,
                JobFailureInput(job_id=input.job_id, message=str(exc.cause or exc)),
                start_to_close_timeout=timedelta(seconds=30),
            )
            raise
