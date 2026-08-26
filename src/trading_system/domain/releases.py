from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from trading_system.domain.strategies import (
    SUPPORTED_STRATEGIES,
    BuiltinStrategyRegistry,
)

ReleaseState = Literal["draft", "approved_for_paper", "retired"]
ReleaseAction = Literal["create", "approve_for_paper", "retire"]

EXECUTION_MODEL = "signal_on_completed_close_fill_next_open"

TRANSITIONS: dict[tuple[ReleaseState, ReleaseAction], ReleaseState] = {
    ("draft", "approve_for_paper"): "approved_for_paper",
    ("draft", "retire"): "retired",
    ("approved_for_paper", "retire"): "retired",
}


def canonical_json(value: Mapping[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def parameters_digest(parameters: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(dict(parameters)).encode()).hexdigest()


def parse_strategy_version(strategy_name: str) -> str:
    if not strategy_name.endswith("_v1"):
        raise ValueError(f"unsupported strategy name: {strategy_name}")
    return "v1"


@dataclass(frozen=True, slots=True)
class ReleaseEvidence:
    experiment_state: str
    validation_mode: str
    strategy_name: str
    configuration: Mapping[str, Any]
    dataset_content_sha256: str | None
    experiment_object_prefix: str | None
    parameters: Mapping[str, Any]
    training_backtest_id: uuid.UUID
    selected_in_fold: bool


@dataclass(frozen=True, slots=True)
class ReleaseSnapshot:
    strategy_name: str
    strategy_version: str
    symbol: str
    parameters: dict[str, Any]
    dataset_id: uuid.UUID
    dataset_content_sha256: str
    experiment_id: uuid.UUID
    experiment_object_prefix: str | None
    fold_number: int
    candidate_ordinal: int
    training_backtest_id: uuid.UUID
    selected_in_fold: bool
    execution: dict[str, Any]
    software_version: str


def build_execution(configuration: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "model": EXECUTION_MODEL,
        "initial_cash": float(configuration["initial_cash"]),
        "commission_bps": float(configuration["commission_bps"]),
        "slippage_bps": float(configuration["slippage_bps"]),
    }


def validate_create_evidence(evidence: ReleaseEvidence) -> None:
    if evidence.experiment_state != "ready":
        raise ValueError("experiment is not ready")
    if evidence.validation_mode != "walk_forward":
        raise ValueError("only walk-forward experiments can back a release")
    if evidence.strategy_name not in SUPPORTED_STRATEGIES:
        raise ValueError("unsupported strategy for release")
    if not evidence.dataset_content_sha256:
        raise ValueError("dataset content hash is missing")
    if evidence.experiment_object_prefix is None:
        raise ValueError("experiment artifacts are missing")
    symbol = str(evidence.parameters.get("symbol", "SPY")).upper()
    if symbol != "SPY":
        raise ValueError("only SPY releases are supported")
    registry = BuiltinStrategyRegistry()
    registry.build(evidence.strategy_name, evidence.parameters)


def build_snapshot(
    *,
    evidence: ReleaseEvidence,
    dataset_id: uuid.UUID,
    experiment_id: uuid.UUID,
    fold_number: int,
    candidate_ordinal: int,
    software_version: str,
) -> ReleaseSnapshot:
    validate_create_evidence(evidence)
    parameters = dict(evidence.parameters)
    return ReleaseSnapshot(
        strategy_name=evidence.strategy_name,
        strategy_version=parse_strategy_version(evidence.strategy_name),
        symbol=str(parameters["symbol"]).upper(),
        parameters=parameters,
        dataset_id=dataset_id,
        dataset_content_sha256=evidence.dataset_content_sha256 or "",
        experiment_id=experiment_id,
        experiment_object_prefix=evidence.experiment_object_prefix,
        fold_number=fold_number,
        candidate_ordinal=candidate_ordinal,
        training_backtest_id=evidence.training_backtest_id,
        selected_in_fold=evidence.selected_in_fold,
        execution=build_execution(evidence.configuration),
        software_version=software_version,
    )


def validate_approval_evidence(
    snapshot: ReleaseSnapshot,
    live: ReleaseEvidence,
) -> None:
    validate_create_evidence(live)
    if parameters_digest(live.parameters) != parameters_digest(snapshot.parameters):
        raise ValueError("experiment evidence changed since release creation")
    if live.dataset_content_sha256 != snapshot.dataset_content_sha256:
        raise ValueError("dataset content hash changed since release creation")
    if live.training_backtest_id != snapshot.training_backtest_id:
        raise ValueError("candidate evidence changed since release creation")


def transition(current: ReleaseState, action: ReleaseAction) -> ReleaseState | None:
    if action == "create":
        return "draft"
    if action == "approve_for_paper" and current == "approved_for_paper":
        return None
    if action == "retire" and current == "retired":
        return None
    target = TRANSITIONS.get((current, action))
    if target is None:
        raise ValueError(f"invalid transition from {current} via {action}")
    return target


def assert_paper_deployable(state: ReleaseState) -> None:
    if state != "approved_for_paper":
        raise ValueError("release is not approved for paper deployment")


def build_release_manifest(snapshot: ReleaseSnapshot) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "software_version": snapshot.software_version,
        "strategy": snapshot.strategy_name,
        "strategy_version": snapshot.strategy_version,
        "symbol": snapshot.symbol,
        "parameters": snapshot.parameters,
        "execution": snapshot.execution,
        "dataset_id": str(snapshot.dataset_id),
        "dataset_content_sha256": snapshot.dataset_content_sha256,
        "experiment_id": str(snapshot.experiment_id),
        "experiment_object_prefix": snapshot.experiment_object_prefix,
        "evidence": {
            "fold_number": snapshot.fold_number,
            "candidate_ordinal": snapshot.candidate_ordinal,
            "training_backtest_id": str(snapshot.training_backtest_id),
            "selected_in_fold": snapshot.selected_in_fold,
        },
    }
