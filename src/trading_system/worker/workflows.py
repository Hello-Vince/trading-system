from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, CancelledError, ChildWorkflowError

with workflow.unsafe.imports_passed_through():
    from trading_system.worker.activities import (
        execute_backtest,
        finalize_experiment,
        ingest_dataset,
        mark_job_failed,
        prepare_experiment,
        prepare_fold_training,
        select_experiment_winner,
        select_fold_winner,
    )
    from trading_system.worker.contracts import (
        ExperimentFinalizeInput,
        FoldWorkflowInput,
        JobFailureInput,
        JobWorkflowInput,
        PaperDecisionWorkflowInput,
        PaperDispatchWorkflowInput,
    )
    from trading_system.worker.paper_activities import (
        list_active_paper_deployments,
        resolve_paper_session_wait_activity,
        run_paper_daily_session,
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


async def _run_training_batches(children: list[dict[str, str]]) -> None:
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
            if prepared["mode"] == "walk_forward":
                for fold in prepared["folds"]:
                    fold_input = FoldWorkflowInput(
                        job_id=input.job_id,
                        resource_id=input.resource_id,
                        fold_number=int(fold["fold_number"]),
                    )
                    fold_prepared = await workflow.execute_activity(
                        prepare_fold_training,
                        fold_input,
                        start_to_close_timeout=timedelta(minutes=10),
                        heartbeat_timeout=timedelta(minutes=1),
                        retry_policy=_RETRY_POLICY,
                    )
                    await _run_training_batches(
                        list(fold_prepared["training_backtests"])
                    )
                    test = await workflow.execute_activity(
                        select_fold_winner,
                        fold_input,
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
                    ),
                    start_to_close_timeout=timedelta(minutes=10),
                    heartbeat_timeout=timedelta(minutes=1),
                    retry_policy=_RETRY_POLICY,
                )

            children = list(prepared["training_backtests"])
            await _run_training_batches(children)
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


@workflow.defn
class PaperDailyDecisionWorkflow:
    @workflow.run
    async def run(self, input: PaperDecisionWorkflowInput) -> dict[str, Any]:
        workflow_id = input.workflow_id or workflow.info().workflow_id
        try:
            wait_info = await workflow.execute_activity(
                resolve_paper_session_wait_activity,
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=_RETRY_POLICY,
            )
            if wait_info.get("no_trade_reason") is None:
                wait_seconds = int(wait_info.get("wait_seconds", 0))
                if wait_seconds > 0:
                    await workflow.sleep(timedelta(seconds=wait_seconds))
            payload = PaperDecisionWorkflowInput(
                deployment_id=input.deployment_id,
                trigger=input.trigger,
                execution_session=wait_info.get(
                    "execution_session", input.execution_session
                ),
                job_id=input.job_id,
                workflow_id=workflow_id,
                cancelled=False,
            )
            return await workflow.execute_activity(
                run_paper_daily_session,
                payload,
                start_to_close_timeout=timedelta(minutes=15),
                heartbeat_timeout=timedelta(minutes=1),
                retry_policy=_RETRY_POLICY,
            )
        except CancelledError:
            await workflow.execute_activity(
                run_paper_daily_session,
                PaperDecisionWorkflowInput(
                    deployment_id=input.deployment_id,
                    trigger=input.trigger,
                    execution_session=input.execution_session,
                    job_id=input.job_id,
                    workflow_id=workflow_id,
                    cancelled=True,
                ),
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=_RETRY_POLICY,
            )
            raise
        except ActivityError as exc:
            if input.job_id is not None:
                await workflow.execute_activity(
                    mark_job_failed,
                    JobFailureInput(job_id=input.job_id, message=str(exc.cause or exc)),
                    start_to_close_timeout=timedelta(seconds=30),
                )
            raise


@workflow.defn
class PaperDailyDispatchWorkflow:
    @workflow.run
    async def run(self, input: PaperDispatchWorkflowInput) -> dict[str, Any]:
        wait_info = await workflow.execute_activity(
            resolve_paper_session_wait_activity,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=_RETRY_POLICY,
        )
        execution_session = wait_info["execution_session"]
        active = await workflow.execute_activity(
            list_active_paper_deployments,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=_RETRY_POLICY,
        )
        started: list[str] = []
        for deployment_id in active["deployment_ids"]:
            child_id = f"paper-decision-{deployment_id}-{execution_session}"
            await workflow.start_child_workflow(
                PaperDailyDecisionWorkflow.run,
                PaperDecisionWorkflowInput(
                    deployment_id=deployment_id,
                    trigger=input.trigger,
                    execution_session=execution_session,
                ),
                id=child_id,
            )
            started.append(child_id)
        return {
            "execution_session": execution_session,
            "started_workflows": started,
        }
