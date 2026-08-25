from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor

import structlog
from temporalio.worker import Worker

from trading_system.config import get_settings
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
from trading_system.worker.workflows import (
    BacktestWorkflow,
    DatasetWorkflow,
    ExperimentWorkflow,
)


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger = structlog.get_logger(__name__)
    client = await connect_temporal(settings)
    worker = Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=[DatasetWorkflow, BacktestWorkflow, ExperimentWorkflow],
        activities=[
            ingest_dataset,
            execute_backtest,
            prepare_experiment,
            prepare_fold_training,
            select_experiment_winner,
            select_fold_winner,
            finalize_experiment,
            mark_job_failed,
        ],
        activity_executor=ThreadPoolExecutor(max_workers=4),
        max_concurrent_activities=4,
    )
    logger.info("worker.started", task_queue=settings.temporal_task_queue)
    await worker.run()


if __name__ == "__main__":
    asyncio.run(run())
