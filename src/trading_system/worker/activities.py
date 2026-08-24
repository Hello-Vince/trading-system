from __future__ import annotations

import asyncio
import json
import uuid
from datetime import date
from functools import lru_cache
from typing import Any

import structlog
from temporalio import activity

from trading_system import __version__
from trading_system.application.artifacts import dataframe_parquet, json_bytes
from trading_system.application.repositories import set_job_state
from trading_system.config import Settings, get_settings
from trading_system.domain.backtest import ProportionalExecutionModel, run_backtest
from trading_system.domain.data import (
    bars_from_bytes,
    bars_to_parquet,
    build_manifest,
    content_sha256,
    manifest_to_bytes,
)
from trading_system.domain.interfaces import MarketDataRequest
from trading_system.domain.strategies import BuiltinStrategyRegistry
from trading_system.infrastructure.database import Database
from trading_system.infrastructure.market_data import AlpacaMarketDataProvider
from trading_system.infrastructure.models import Backtest, Dataset, Job
from trading_system.infrastructure.storage import S3ArtifactStore
from trading_system.worker.contracts import JobFailureInput, JobWorkflowInput


@lru_cache
def _database() -> Database:
    return Database(get_settings().database_url)


@lru_cache
def _store() -> S3ArtifactStore:
    settings = get_settings()
    return S3ArtifactStore(
        bucket=settings.s3_bucket,
        region=settings.s3_region,
        endpoint_url=settings.s3_endpoint_url,
        access_key=settings.s3_access_key.get_secret_value(),
        secret_key=settings.s3_secret_key.get_secret_value(),
    )


def _alpaca(settings: Settings) -> AlpacaMarketDataProvider:
    key = settings.alpaca_api_key.get_secret_value() if settings.alpaca_api_key else ""
    secret = (
        settings.alpaca_secret_key.get_secret_value()
        if settings.alpaca_secret_key
        else ""
    )
    return AlpacaMarketDataProvider(key, secret)


@activity.defn
async def ingest_dataset(input: JobWorkflowInput) -> dict[str, Any]:
    job_id = uuid.UUID(input.job_id)
    dataset_id = uuid.UUID(input.resource_id)
    database = _database()
    store = _store()
    settings = get_settings()
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        job_id=str(job_id),
        workflow_id=activity.info().workflow_id,
        resource_id=str(dataset_id),
    )

    async with database.sessions() as session:
        job = await session.get(Job, job_id)
        dataset = await session.get(Dataset, dataset_id)
        if job is None or dataset is None:
            raise ValueError("dataset job or resource does not exist")
        if dataset.state == "ready" and dataset.content_hash:
            return {
                "dataset_id": str(dataset_id),
                "content_sha256": dataset.content_hash,
            }
        await set_job_state(session, job_id, state="running", stage="loading")
        await session.commit()
        payload = dict(job.request_payload)
        owner_id = job.owner_id

    activity.heartbeat("loading")
    if dataset.source == "alpaca":
        request = MarketDataRequest(
            symbols=tuple(payload["symbols"]),
            start_date=date.fromisoformat(payload["start_date"]),
            end_date=date.fromisoformat(payload["end_date"]),
            feed=str(payload.get("feed", "iex")),
            adjustment=str(payload.get("adjustment", "all")),
        )
        activity.heartbeat("fetching_alpaca")
        bars = await asyncio.to_thread(_alpaca(settings).fetch_daily_bars, request)
        source_metadata = {"feed": request.feed, "adjustment": request.adjustment}
    else:
        raw_key = str(payload["raw_object_key"])
        activity.heartbeat("reading_upload")
        raw = await asyncio.to_thread(store.get_bytes, raw_key)
        bars = bars_from_bytes(raw, str(payload["file_type"]))
        source_metadata = {
            "file_type": payload["file_type"],
            "adjustment": payload["adjustment"],
        }

    activity.heartbeat("validating")
    parquet = bars_to_parquet(bars)
    digest = content_sha256(parquet)
    manifest = build_manifest(
        bars,
        source=dataset.source,
        metadata=source_metadata,
        digest=digest,
        retrieved_at=dataset.created_at,
    )
    prefix = f"owners/{owner_id}/datasets/{dataset_id}"
    activity.heartbeat("writing_artifacts")
    await asyncio.to_thread(
        store.put_bytes,
        f"{prefix}/bars.parquet",
        parquet,
        "application/vnd.apache.parquet",
    )
    await asyncio.to_thread(
        store.put_bytes,
        f"{prefix}/manifest.json",
        manifest_to_bytes(manifest),
        "application/json",
    )

    async with database.sessions() as session:
        stored = await session.get(Dataset, dataset_id)
        if stored is None:
            raise ValueError("dataset disappeared during ingestion")
        stored.state = "ready"
        stored.symbols = list(manifest["symbols"])
        stored.start_date = date.fromisoformat(str(manifest["start_date"]))
        stored.end_date = date.fromisoformat(str(manifest["end_date"]))
        stored.object_prefix = prefix
        stored.content_hash = digest
        stored.manifest = manifest
        await set_job_state(session, job_id, state="succeeded", stage="completed")
        await session.commit()
    return {"dataset_id": str(dataset_id), "content_sha256": digest}


@activity.defn
async def execute_backtest(input: JobWorkflowInput) -> dict[str, Any]:
    job_id = uuid.UUID(input.job_id)
    backtest_id = uuid.UUID(input.resource_id)
    database = _database()
    store = _store()
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        job_id=str(job_id),
        workflow_id=activity.info().workflow_id,
        resource_id=str(backtest_id),
    )
    async with database.sessions() as session:
        backtest = await session.get(Backtest, backtest_id)
        if backtest is None:
            raise ValueError("backtest resource does not exist")
        if backtest.state == "ready" and backtest.metrics is not None:
            return {"backtest_id": str(backtest_id), "metrics": backtest.metrics}
        dataset = await session.get(Dataset, backtest.dataset_id)
        if dataset is None or dataset.state != "ready" or not dataset.object_prefix:
            raise ValueError("backtest dataset is not ready")
        job = await session.get(Job, job_id)
        if job is None:
            raise ValueError("backtest job does not exist")
        await set_job_state(session, job_id, state="running", stage="loading_dataset")
        await session.commit()
        owner_id = backtest.owner_id
        strategy_name = backtest.strategy_name
        strategy_parameters = dict(backtest.strategy_parameters)
        configuration = dict(backtest.configuration)
        dataset_prefix = dataset.object_prefix
        dataset_hash = dataset.content_hash

    activity.heartbeat("loading_dataset")
    data = await asyncio.to_thread(store.get_bytes, f"{dataset_prefix}/bars.parquet")
    bars = bars_from_bytes(data, "parquet")
    strategy = BuiltinStrategyRegistry().build(strategy_name, strategy_parameters)
    execution = ProportionalExecutionModel(
        commission_bps=float(configuration["commission_bps"]),
        slippage_bps=float(configuration["slippage_bps"]),
    )
    activity.heartbeat("running_backtest")
    result = await asyncio.to_thread(
        run_backtest,
        bars,
        strategy,
        execution,
        initial_cash=float(configuration["initial_cash"]),
    )
    prefix = f"owners/{owner_id}/backtests/{backtest_id}"
    reproducibility = {
        "schema_version": 1,
        "software_version": __version__,
        "dataset_id": str(backtest.dataset_id),
        "dataset_content_sha256": dataset_hash,
        "strategy": strategy_name,
        "strategy_parameters": strategy_parameters,
        "configuration": configuration,
        "execution": "signal_on_completed_close_fill_next_open",
    }
    artifacts = {
        "equity_curve.parquet": (
            dataframe_parquet(result.equity_curve),
            "application/vnd.apache.parquet",
        ),
        "positions.parquet": (
            dataframe_parquet(result.positions),
            "application/vnd.apache.parquet",
        ),
        "trades.parquet": (
            dataframe_parquet(result.trades),
            "application/vnd.apache.parquet",
        ),
        "summary.json": (json_bytes(result.summary), "application/json"),
        "manifest.json": (json_bytes(reproducibility), "application/json"),
    }
    activity.heartbeat("writing_artifacts")
    for filename, (body, content_type) in artifacts.items():
        await asyncio.to_thread(
            store.put_bytes, f"{prefix}/{filename}", body, content_type
        )

    async with database.sessions() as session:
        stored = await session.get(Backtest, backtest_id)
        if stored is None:
            raise ValueError("backtest disappeared during execution")
        stored.state = "ready"
        stored.metrics = json.loads(json.dumps(result.summary))
        stored.object_prefix = prefix
        await set_job_state(session, job_id, state="succeeded", stage="completed")
        await session.commit()
    return {"backtest_id": str(backtest_id), "metrics": result.summary}


@activity.defn
async def mark_job_failed(input: JobFailureInput) -> None:
    database = _database()
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        job_id=input.job_id,
        workflow_id=activity.info().workflow_id,
    )
    async with database.sessions() as session:
        job = await session.get(Job, uuid.UUID(input.job_id))
        if job is None:
            return
        await set_job_state(
            session,
            job.id,
            state="failed",
            stage="failed",
            error_code="job_failed",
            error_message=input.message[:1000],
        )
        if job.kind == "dataset":
            dataset_resource = await session.get(Dataset, job.resource_id)
            if dataset_resource is not None:
                dataset_resource.state = "failed"
        else:
            backtest_resource = await session.get(Backtest, job.resource_id)
            if backtest_resource is not None:
                backtest_resource.state = "failed"
        await session.commit()
