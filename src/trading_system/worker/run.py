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
    ingest_dataset,
    mark_job_failed,
)
from trading_system.worker.workflows import BacktestWorkflow, DatasetWorkflow


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger = structlog.get_logger(__name__)
    client = await connect_temporal(settings)
    worker = Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=[DatasetWorkflow, BacktestWorkflow],
        activities=[ingest_dataset, execute_backtest, mark_job_failed],
        activity_executor=ThreadPoolExecutor(max_workers=2),
        max_concurrent_activities=2,
    )
    logger.info("worker.started", task_queue=settings.temporal_task_queue)
    await worker.run()


if __name__ == "__main__":
    asyncio.run(run())
