from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from temporalio import activity
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from trading_system.worker.contracts import (
    PaperDecisionWorkflowInput,
    PaperDispatchWorkflowInput,
)
from trading_system.worker.workflows import (
    PaperDailyDecisionWorkflow,
    PaperDailyDispatchWorkflow,
)

TASK_QUEUE = "paper-test"


@activity.defn(name="resolve_paper_session_wait_activity")
async def mock_resolve_session_wait() -> dict[str, Any]:
    return {
        "wait_seconds": 0,
        "execution_session": "2026-01-15",
        "no_trade_reason": None,
    }


@activity.defn(name="list_active_paper_deployments")
async def mock_list_active_deployments() -> dict[str, Any]:
    return {"deployment_ids": ["11111111-1111-1111-1111-111111111111"]}


@activity.defn(name="run_paper_daily_session")
async def mock_run_daily_session(input: PaperDecisionWorkflowInput) -> dict[str, Any]:
    return {
        "decision_id": str(uuid.uuid4()),
        "outcome": "submitted",
        "deployment_id": input.deployment_id,
        "workflow_id": input.workflow_id,
    }


@pytest.mark.asyncio
async def test_paper_dispatch_workflow_starts_child_for_active_deployment() -> None:
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue=TASK_QUEUE,
            workflows=[PaperDailyDispatchWorkflow, PaperDailyDecisionWorkflow],
            activities=[
                mock_resolve_session_wait,
                mock_list_active_deployments,
                mock_run_daily_session,
            ],
        ),
    ):
        result = await env.client.execute_workflow(
            PaperDailyDispatchWorkflow.run,
            PaperDispatchWorkflowInput(trigger="scheduled"),
            id="paper-dispatch-2026-01-15",
            task_queue=TASK_QUEUE,
        )
        assert result["execution_session"] == "2026-01-15"
        assert result["started_workflows"] == [
            "paper-decision-11111111-1111-1111-1111-111111111111-2026-01-15"
        ]


@pytest.mark.asyncio
async def test_paper_decision_workflow_rejects_duplicate_id() -> None:
    deployment_id = "22222222-2222-2222-2222-222222222222"
    workflow_id = f"paper-decision-{deployment_id}-2026-01-15"
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue=TASK_QUEUE,
            workflows=[PaperDailyDecisionWorkflow],
            activities=[mock_resolve_session_wait, mock_run_daily_session],
        ),
    ):
        await env.client.start_workflow(
            PaperDailyDecisionWorkflow.run,
            PaperDecisionWorkflowInput(
                deployment_id=deployment_id,
                trigger="manual",
                execution_session="2026-01-15",
                workflow_id=workflow_id,
            ),
            id=workflow_id,
            task_queue=TASK_QUEUE,
        )
        with pytest.raises(WorkflowAlreadyStartedError):
            await env.client.execute_workflow(
                PaperDailyDecisionWorkflow.run,
                PaperDecisionWorkflowInput(
                    deployment_id=deployment_id,
                    trigger="manual",
                    execution_session="2026-01-15",
                    workflow_id=workflow_id,
                ),
                id=workflow_id,
                task_queue=TASK_QUEUE,
            )


@pytest.mark.asyncio
async def test_paper_decision_workflow_waits_before_session_activity() -> None:
    wait_calls = 0

    @activity.defn(name="resolve_paper_session_wait_activity")
    async def delayed_open() -> dict[str, Any]:
        nonlocal wait_calls
        wait_calls += 1
        return {
            "wait_seconds": 30,
            "execution_session": "2026-01-15",
            "no_trade_reason": None,
        }

    run_calls = 0

    @activity.defn(name="run_paper_daily_session")
    async def counting_run(input: PaperDecisionWorkflowInput) -> dict[str, Any]:
        nonlocal run_calls
        run_calls += 1
        return {"decision_id": str(uuid.uuid4()), "outcome": "submitted"}

    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(
            env.client,
            task_queue=TASK_QUEUE,
            workflows=[PaperDailyDecisionWorkflow],
            activities=[delayed_open, counting_run],
        ),
    ):
        await env.client.execute_workflow(
            PaperDailyDecisionWorkflow.run,
            PaperDecisionWorkflowInput(
                deployment_id="33333333-3333-3333-3333-333333333333",
                trigger="scheduled",
                execution_session="2026-01-15",
            ),
            id="paper-decision-wait-test",
            task_queue=TASK_QUEUE,
            execution_timeout=timedelta(minutes=1),
        )
        assert wait_calls == 1
        assert run_calls == 1
