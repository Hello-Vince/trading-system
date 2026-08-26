from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor

import structlog
from temporalio.worker import Worker

from trading_system.config import get_settings
from trading_system.infrastructure.paper_schedule import ensure_paper_dispatch_schedule
from trading_system.infrastructure.temporal import connect_temporal
from trading_system.logging import configure_logging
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
from trading_system.worker.paper_activities import (
    list_active_paper_deployments,
    resolve_paper_session_wait_activity,
    run_paper_daily_session,
)
from trading_system.worker.workflows import (
    BacktestWorkflow,
    DatasetWorkflow,
    ExperimentWorkflow,
    PaperDailyDecisionWorkflow,
    PaperDailyDispatchWorkflow,
)


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.secret_values())
    logger = structlog.get_logger(__name__)
    client = await connect_temporal(settings)
    await ensure_paper_dispatch_schedule(client, settings)
    worker = Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=[
            DatasetWorkflow,
            BacktestWorkflow,
            ExperimentWorkflow,
            PaperDailyDecisionWorkflow,
            PaperDailyDispatchWorkflow,
        ],
        activities=[
            ingest_dataset,
            execute_backtest,
            prepare_experiment,
            prepare_fold_training,
            select_experiment_winner,
            select_fold_winner,
            finalize_experiment,
            mark_job_failed,
            list_active_paper_deployments,
            resolve_paper_session_wait_activity,
            run_paper_daily_session,
        ],
        activity_executor=ThreadPoolExecutor(max_workers=4),
        max_concurrent_activities=4,
    )
    logger.info("worker.started", task_queue=settings.temporal_task_queue)
    await worker.run()


if __name__ == "__main__":
    asyncio.run(run())
