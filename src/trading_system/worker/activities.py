from __future__ import annotations

import asyncio
import json
import uuid
from datetime import date
from functools import lru_cache
from typing import Any

import polars as pl
import structlog
from sqlalchemy import select, update
from temporalio import activity

from trading_system import __version__
from trading_system.application.artifacts import dataframe_parquet, json_bytes
from trading_system.application.repositories import request_digest, set_job_state
from trading_system.config import Settings, get_settings
from trading_system.domain.backtest import ProportionalExecutionModel, run_backtest
from trading_system.domain.data import (
    bars_from_bytes,
    bars_to_parquet,
    build_manifest,
    content_sha256,
    manifest_to_bytes,
)
from trading_system.domain.experiments import (
    rank_candidates,
    resolve_experiment_windows,
)
from trading_system.domain.interfaces import MarketDataRequest
from trading_system.domain.strategies import BuiltinStrategyRegistry
from trading_system.infrastructure.database import Database
from trading_system.infrastructure.market_data import AlpacaMarketDataProvider
from trading_system.infrastructure.models import (
    Backtest,
    Dataset,
    Experiment,
    ExperimentCandidate,
    Job,
)
from trading_system.infrastructure.storage import S3ArtifactStore
from trading_system.worker.contracts import (
    ExperimentFinalizeInput,
    JobFailureInput,
    JobWorkflowInput,
)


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
        evaluation_start=(
            date.fromisoformat(str(configuration["evaluation_start"]))
            if configuration.get("evaluation_start")
            else None
        ),
        evaluation_end=(
            date.fromisoformat(str(configuration["evaluation_end"]))
            if configuration.get("evaluation_end")
            else None
        ),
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


def _window_dict(value: Any) -> dict[str, Any]:
    return {
        "requested_start": value.requested_start.isoformat(),
        "requested_end": value.requested_end.isoformat(),
        "first_session": value.first_session.isoformat(),
        "last_session": value.last_session.isoformat(),
        "session_count": value.session_count,
    }


async def _training_children(
    session: Any, experiment_id: uuid.UUID
) -> list[dict[str, str]]:
    candidates = (
        await session.scalars(
            select(ExperimentCandidate)
            .where(ExperimentCandidate.experiment_id == experiment_id)
            .order_by(ExperimentCandidate.ordinal)
        )
    ).all()
    if not candidates:
        return []
    resource_ids = [candidate.training_backtest_id for candidate in candidates]
    jobs = (
        await session.scalars(
            select(Job).where(Job.kind == "backtest", Job.resource_id.in_(resource_ids))
        )
    ).all()
    by_resource = {job.resource_id: job for job in jobs}
    if len(by_resource) != len(resource_ids):
        raise ValueError("experiment training jobs are incomplete")
    return [
        {
            "job_id": str(by_resource[resource_id].id),
            "resource_id": str(resource_id),
            "workflow_id": by_resource[resource_id].workflow_id,
        }
        for resource_id in resource_ids
    ]


@activity.defn
async def prepare_experiment(input: JobWorkflowInput) -> dict[str, Any]:
    job_id = uuid.UUID(input.job_id)
    experiment_id = uuid.UUID(input.resource_id)
    database = _database()
    store = _store()
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        job_id=str(job_id),
        workflow_id=activity.info().workflow_id,
        resource_id=str(experiment_id),
    )
    async with database.sessions() as session:
        experiment = await session.get(Experiment, experiment_id)
        job = await session.get(Job, job_id)
        if experiment is None or job is None:
            raise ValueError("experiment job or resource does not exist")
        dataset = await session.get(Dataset, experiment.dataset_id)
        if dataset is None or dataset.state != "ready" or not dataset.object_prefix:
            raise ValueError("experiment dataset is not ready")
        dataset_prefix = dataset.object_prefix
        await set_job_state(session, job_id, state="running", stage="validating")
        experiment.state = "running"
        await session.commit()

    activity.heartbeat("loading_dataset")
    raw = await asyncio.to_thread(store.get_bytes, f"{dataset_prefix}/bars.parquet")
    bars = bars_from_bytes(raw, "parquet")
    grid = dict(experiment.parameter_grid)
    max_warmup = max(int(value) for value in grid["long_windows"])
    training_window, test_window = resolve_experiment_windows(
        bars,
        training_start=experiment.training_start,
        training_end=experiment.training_end,
        test_start=experiment.test_start,
        test_end=experiment.test_end,
        warmup_bars=max_warmup,
    )
    resolved_windows = {
        "training": _window_dict(training_window),
        "test": _window_dict(test_window),
    }

    async with database.sessions() as session:
        children = await _training_children(session, experiment_id)
        if not children:
            stored = await session.get(Experiment, experiment_id)
            if stored is None:
                raise ValueError("experiment resource disappeared")
            ordinal = 0
            for short_window in grid["short_windows"]:
                for long_window in grid["long_windows"]:
                    parameters = {
                        "symbol": "SPY",
                        "short_window": int(short_window),
                        "long_window": int(long_window),
                    }
                    configuration = {
                        **dict(stored.configuration),
                        "evaluation_start": stored.training_start.isoformat(),
                        "evaluation_end": stored.training_end.isoformat(),
                    }
                    backtest = Backtest(
                        id=uuid.uuid4(),
                        owner_id=stored.owner_id,
                        dataset_id=stored.dataset_id,
                        state="pending",
                        strategy_name=stored.strategy_name,
                        strategy_parameters=parameters,
                        configuration=configuration,
                        metrics=None,
                        object_prefix=None,
                    )
                    child_job_id = uuid.uuid4()
                    payload = {
                        "dataset_id": str(stored.dataset_id),
                        "strategy": stored.strategy_name,
                        "parameters": parameters,
                        **configuration,
                    }
                    child_job = Job(
                        id=child_job_id,
                        owner_id=stored.owner_id,
                        kind="backtest",
                        state="queued",
                        stage="queued",
                        workflow_id=f"backtest-{child_job_id}",
                        resource_id=backtest.id,
                        request_payload=payload,
                        request_hash=request_digest(payload),
                        idempotency_key=None,
                        error_code=None,
                        error_message=None,
                    )
                    candidate = ExperimentCandidate(
                        experiment_id=stored.id,
                        ordinal=ordinal,
                        parameters=parameters,
                        training_backtest_id=backtest.id,
                        training_rank=None,
                        selected=False,
                        test_backtest_id=None,
                    )
                    session.add_all([backtest, child_job, candidate])
                    ordinal += 1
            await set_job_state(
                session, job_id, state="running", stage="training_candidates"
            )
            await session.commit()
            children = await _training_children(session, experiment_id)
    return {
        "training_backtests": children,
        "resolved_windows": resolved_windows,
    }


@activity.defn
async def select_experiment_winner(input: JobWorkflowInput) -> dict[str, Any]:
    job_id = uuid.UUID(input.job_id)
    experiment_id = uuid.UUID(input.resource_id)
    database = _database()
    async with database.sessions() as session:
        experiment = await session.get(Experiment, experiment_id)
        if experiment is None:
            raise ValueError("experiment resource does not exist")
        rows = (
            await session.execute(
                select(ExperimentCandidate, Backtest)
                .join(Backtest, Backtest.id == ExperimentCandidate.training_backtest_id)
                .where(ExperimentCandidate.experiment_id == experiment_id)
            )
        ).all()
        ranking_input: list[dict[str, Any]] = []
        by_ordinal: dict[int, ExperimentCandidate] = {}
        for candidate, backtest in rows:
            if backtest.state != "ready" or backtest.metrics is None:
                raise ValueError("all training backtests must be ready before ranking")
            ranking_input.append(
                {
                    "ordinal": candidate.ordinal,
                    "parameters": candidate.parameters,
                    "metrics": backtest.metrics,
                }
            )
            by_ordinal[candidate.ordinal] = candidate
        ranked = rank_candidates(ranking_input)
        if not ranked:
            raise ValueError("experiment contains no candidates")
        winner_ordinal = int(ranked[0]["ordinal"])
        for rank, item in enumerate(ranked, start=1):
            candidate = by_ordinal[int(item["ordinal"])]
            candidate.training_rank = rank
            candidate.selected = candidate.ordinal == winner_ordinal
        winner = by_ordinal[winner_ordinal]
        experiment.winner_training_backtest_id = winner.training_backtest_id
        await set_job_state(session, job_id, state="running", stage="winner_selected")
        await session.commit()

        await session.refresh(winner)
        if winner.test_backtest_id is not None:
            existing_job = await session.scalar(
                select(Job).where(
                    Job.kind == "backtest",
                    Job.resource_id == winner.test_backtest_id,
                )
            )
            if existing_job is None:
                raise ValueError("winner test job is missing")
            return {
                "job_id": str(existing_job.id),
                "resource_id": str(existing_job.resource_id),
                "workflow_id": existing_job.workflow_id,
            }

        configuration = {
            **dict(experiment.configuration),
            "evaluation_start": experiment.test_start.isoformat(),
            "evaluation_end": experiment.test_end.isoformat(),
        }
        test_backtest = Backtest(
            id=uuid.uuid4(),
            owner_id=experiment.owner_id,
            dataset_id=experiment.dataset_id,
            state="pending",
            strategy_name=experiment.strategy_name,
            strategy_parameters=dict(winner.parameters),
            configuration=configuration,
            metrics=None,
            object_prefix=None,
        )
        child_job_id = uuid.uuid4()
        payload = {
            "dataset_id": str(experiment.dataset_id),
            "strategy": experiment.strategy_name,
            "parameters": winner.parameters,
            **configuration,
        }
        child_job = Job(
            id=child_job_id,
            owner_id=experiment.owner_id,
            kind="backtest",
            state="queued",
            stage="queued",
            workflow_id=f"backtest-{child_job_id}",
            resource_id=test_backtest.id,
            request_payload=payload,
            request_hash=request_digest(payload),
            idempotency_key=None,
            error_code=None,
            error_message=None,
        )
        session.add_all([test_backtest, child_job])
        winner.test_backtest_id = test_backtest.id
        experiment.winner_test_backtest_id = test_backtest.id
        await set_job_state(session, job_id, state="running", stage="testing_winner")
        await session.commit()
        return {
            "job_id": str(child_job.id),
            "resource_id": str(test_backtest.id),
            "workflow_id": child_job.workflow_id,
        }


@activity.defn
async def finalize_experiment(input: ExperimentFinalizeInput) -> dict[str, Any]:
    job_id = uuid.UUID(input.job_id)
    experiment_id = uuid.UUID(input.resource_id)
    database = _database()
    store = _store()
    async with database.sessions() as session:
        experiment = await session.get(Experiment, experiment_id)
        if experiment is None:
            raise ValueError("experiment resource does not exist")
        if experiment.state == "ready" and experiment.summary is not None:
            return {"experiment_id": str(experiment_id), "summary": experiment.summary}
        dataset = await session.get(Dataset, experiment.dataset_id)
        if dataset is None:
            raise ValueError("experiment dataset does not exist")
        rows = (
            await session.execute(
                select(ExperimentCandidate, Backtest)
                .join(Backtest, Backtest.id == ExperimentCandidate.training_backtest_id)
                .where(ExperimentCandidate.experiment_id == experiment_id)
                .order_by(ExperimentCandidate.training_rank)
            )
        ).all()
        winner_row = next(
            (
                (candidate, backtest)
                for candidate, backtest in rows
                if candidate.selected
            ),
            None,
        )
        if winner_row is None or winner_row[0].test_backtest_id is None:
            raise ValueError("experiment winner is incomplete")
        winner_test = await session.get(Backtest, winner_row[0].test_backtest_id)
        if (
            winner_test is None
            or winner_test.state != "ready"
            or winner_test.metrics is None
        ):
            raise ValueError("winner test backtest is not ready")
        candidate_rows: list[dict[str, Any]] = []
        component_ids: list[dict[str, Any]] = []
        for candidate, training in rows:
            if training.metrics is None:
                raise ValueError("training metrics are missing")
            metrics = training.metrics["strategy"]
            candidate_rows.append(
                {
                    "rank": candidate.training_rank,
                    "short_window": int(candidate.parameters["short_window"]),
                    "long_window": int(candidate.parameters["long_window"]),
                    "training_backtest_id": str(candidate.training_backtest_id),
                    "selected": candidate.selected,
                    "total_return": float(metrics["total_return"]),
                    "cagr": float(metrics["cagr"]),
                    "sharpe": float(metrics["sharpe"]),
                    "max_drawdown": float(metrics["max_drawdown"]),
                    "turnover": float(metrics["turnover"]),
                    "trade_count": int(metrics["trade_count"]),
                }
            )
            component_ids.append(
                {
                    "parameters": candidate.parameters,
                    "training_backtest_id": str(candidate.training_backtest_id),
                    "training_rank": candidate.training_rank,
                    "test_backtest_id": (
                        str(candidate.test_backtest_id)
                        if candidate.test_backtest_id
                        else None
                    ),
                }
            )
        winner, winner_training = winner_row
        summary = {
            "candidate_count": len(rows),
            "selection_metric": experiment.selection_metric,
            "winner": {
                "parameters": winner.parameters,
                "training_backtest_id": str(winner.training_backtest_id),
                "test_backtest_id": str(winner.test_backtest_id),
                "training_metrics": winner_training.metrics,
                "test_metrics": winner_test.metrics,
            },
        }
        manifest = {
            "schema_version": 1,
            "software_version": __version__,
            "dataset_id": str(experiment.dataset_id),
            "dataset_content_sha256": dataset.content_hash,
            "strategy": experiment.strategy_name,
            "symbol": "SPY",
            "parameter_grid": experiment.parameter_grid,
            "resolved_windows": input.resolved_windows,
            "configuration": experiment.configuration,
            "selection": {
                "metric": "sharpe",
                "tie_breakers": [
                    "smaller_max_drawdown_magnitude",
                    "lower_turnover",
                    "lower_short_window",
                    "lower_long_window",
                ],
                "holdout_policy": "winner_only",
            },
            "execution": "signal_on_completed_close_fill_next_open",
            "component_backtests": component_ids,
        }
        owner_id = experiment.owner_id

    prefix = f"owners/{owner_id}/experiments/{experiment_id}"
    artifacts = {
        "summary.json": (json_bytes(summary), "application/json"),
        "candidates.parquet": (
            dataframe_parquet(pl.DataFrame(candidate_rows)),
            "application/vnd.apache.parquet",
        ),
        "manifest.json": (json_bytes(manifest), "application/json"),
    }
    activity.heartbeat("writing_artifacts")
    for filename, (body, content_type) in artifacts.items():
        await asyncio.to_thread(
            store.put_bytes, f"{prefix}/{filename}", body, content_type
        )

    async with database.sessions() as session:
        experiment = await session.get(Experiment, experiment_id)
        if experiment is None:
            raise ValueError("experiment disappeared during finalization")
        experiment.state = "ready"
        experiment.summary = json.loads(json.dumps(summary))
        experiment.object_prefix = prefix
        await set_job_state(session, job_id, state="succeeded", stage="completed")
        await session.commit()
    return {"experiment_id": str(experiment_id), "summary": summary}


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
        elif job.kind == "backtest":
            backtest_resource = await session.get(Backtest, job.resource_id)
            if backtest_resource is not None:
                backtest_resource.state = "failed"
        elif job.kind == "experiment":
            experiment = await session.get(Experiment, job.resource_id)
            if experiment is not None:
                experiment.state = "failed"
            candidate_ids = select(ExperimentCandidate.training_backtest_id).where(
                ExperimentCandidate.experiment_id == job.resource_id
            )
            await session.execute(
                update(Backtest)
                .where(
                    Backtest.id.in_(candidate_ids),
                    Backtest.state.not_in({"ready", "failed", "cancelled"}),
                )
                .values(state="cancelled")
            )
            await session.execute(
                update(Job)
                .where(
                    Job.kind == "backtest",
                    Job.resource_id.in_(candidate_ids),
                    Job.state.not_in({"succeeded", "failed", "cancelled"}),
                )
                .values(state="cancelled", stage="cancelled")
            )
        await session.commit()
