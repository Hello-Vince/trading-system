from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ChildWorkflowError

with workflow.unsafe.imports_passed_through():
    from trading_system.worker.activities import (
        execute_backtest,
        finalize_experiment,
        ingest_dataset,
        mark_job_failed,
        prepare_experiment,
        select_experiment_winner,
    )
    from trading_system.worker.contracts import (
        ExperimentFinalizeInput,
        JobFailureInput,
        JobWorkflowInput,
    )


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


@workflow.defn
class ExperimentWorkflow:
    @workflow.run
    async def run(self, input: JobWorkflowInput) -> dict[str, Any]:
        try:
            prepared = await workflow.execute_activity(
                prepare_experiment,
                input,
                start_to_close_timeout=timedelta(minutes=10),
                heartbeat_timeout=timedelta(minutes=1),
                retry_policy=_RETRY_POLICY,
            )
            children = list(prepared["training_backtests"])
            for offset in range(0, len(children), 4):
                batch = children[offset : offset + 4]
                await asyncio.gather(
                    *(
                        workflow.execute_child_workflow(
                            BacktestWorkflow.run,
                            JobWorkflowInput(
                                job_id=child["job_id"],
                                resource_id=child["resource_id"],
                            ),
                            id=child["workflow_id"],
                        )
                        for child in batch
                    )
                )

            test = await workflow.execute_activity(
                select_experiment_winner,
                input,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=_RETRY_POLICY,
            )
            await workflow.execute_child_workflow(
                BacktestWorkflow.run,
                JobWorkflowInput(
                    job_id=test["job_id"], resource_id=test["resource_id"]
                ),
                id=test["workflow_id"],
            )
            return await workflow.execute_activity(
                finalize_experiment,
                ExperimentFinalizeInput(
                    job_id=input.job_id,
                    resource_id=input.resource_id,
                    resolved_windows=dict(prepared["resolved_windows"]),
                ),
                start_to_close_timeout=timedelta(minutes=10),
                heartbeat_timeout=timedelta(minutes=1),
                retry_policy=_RETRY_POLICY,
            )
        except (ActivityError, ChildWorkflowError) as exc:
            await workflow.execute_activity(
                mark_job_failed,
                JobFailureInput(job_id=input.job_id, message=str(exc.cause or exc)),
                start_to_close_timeout=timedelta(seconds=30),
            )
            raise
