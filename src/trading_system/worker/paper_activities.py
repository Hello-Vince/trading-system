from __future__ import annotations

import uuid
from datetime import date
from typing import Any, cast

import structlog
from temporalio import activity

from trading_system.application.paper_daily import (
    list_active_deployment_ids,
    resolve_paper_session_wait,
    run_daily_paper_session,
)
from trading_system.application.repositories import set_job_state
from trading_system.config import get_settings
from trading_system.domain.paper_session import (
    DecisionTrigger,
    paper_decision_workflow_id,
)
from trading_system.infrastructure.broker import build_broker_gateway
from trading_system.infrastructure.market_data import build_market_data_provider
from trading_system.worker.activities import _database, _store
from trading_system.worker.contracts import PaperDecisionWorkflowInput

logger = structlog.get_logger(__name__)


@activity.defn
async def list_active_paper_deployments() -> dict[str, Any]:
    database = _database()
    async with database.sessions() as session:
        deployment_ids = await list_active_deployment_ids(session)
    return {"deployment_ids": deployment_ids}


@activity.defn
async def resolve_paper_session_wait_activity() -> dict[str, Any]:
    settings = get_settings()
    gateway = build_broker_gateway(settings)
    return await resolve_paper_session_wait(gateway)


@activity.defn
async def run_paper_daily_session(input: PaperDecisionWorkflowInput) -> dict[str, Any]:
    settings = get_settings()
    database = _database()
    store = _store()
    gateway = build_broker_gateway(settings)
    market_data = build_market_data_provider(settings)
    deployment_id = uuid.UUID(input.deployment_id)
    workflow_id = input.workflow_id or paper_decision_workflow_id(
        input.deployment_id, date.fromisoformat(input.execution_session)
    )
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        deployment_id=input.deployment_id,
        workflow_id=workflow_id,
        trigger=input.trigger,
    )
    async with database.sessions() as session:
        result = await run_daily_paper_session(
            session,
            store,
            gateway,
            market_data,
            settings,
            deployment_id=deployment_id,
            trigger=cast(DecisionTrigger, input.trigger),
            workflow_id=workflow_id,
            cancelled=input.cancelled,
        )
        if input.job_id is not None:
            await set_job_state(
                session,
                uuid.UUID(input.job_id),
                state="succeeded",
                stage="completed",
            )
        await session.commit()
    return result
