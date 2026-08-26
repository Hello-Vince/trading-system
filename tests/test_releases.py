from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

import pytest

from trading_system.domain.releases import (
    ReleaseEvidence,
    ReleaseSnapshot,
    assert_paper_deployable,
    build_execution,
    build_release_manifest,
    build_snapshot,
    parameters_digest,
    transition,
    validate_approval_evidence,
    validate_create_evidence,
)


def ready_evidence(**overrides: Any) -> ReleaseEvidence:
    base: dict[str, Any] = {
        "experiment_state": "ready",
        "validation_mode": "walk_forward",
        "strategy_name": "sma_trend_v1",
        "configuration": {
            "initial_cash": 100_000,
            "commission_bps": 0,
            "slippage_bps": 5,
        },
        "dataset_content_sha256": "abc123",
        "experiment_object_prefix": "owners/x/experiments/y",
        "parameters": {"symbol": "SPY", "short_window": 20, "long_window": 50},
        "training_backtest_id": uuid.uuid4(),
        "selected_in_fold": False,
    }
    base.update(overrides)
    return ReleaseEvidence(**base)


def sample_snapshot(**overrides: Any) -> ReleaseSnapshot:
    base = build_snapshot(
        evidence=ready_evidence(),
        dataset_id=uuid.uuid4(),
        experiment_id=uuid.uuid4(),
        fold_number=1,
        candidate_ordinal=0,
        software_version="0.1.0",
    )
    if not overrides:
        return base
    return replace(base, **overrides)


def test_validate_create_evidence_requires_ready_walk_forward() -> None:
    with pytest.raises(ValueError, match="not ready"):
        validate_create_evidence(ready_evidence(experiment_state="running"))
    with pytest.raises(ValueError, match="walk-forward"):
        validate_create_evidence(ready_evidence(validation_mode="fixed"))


def test_validate_create_evidence_requires_dataset_hash_and_artifacts() -> None:
    with pytest.raises(ValueError, match="content hash"):
        validate_create_evidence(ready_evidence(dataset_content_sha256=None))
    with pytest.raises(ValueError, match="artifacts"):
        validate_create_evidence(ready_evidence(experiment_object_prefix=None))


def test_validate_create_evidence_rejects_invalid_parameters() -> None:
    with pytest.raises(ValueError, match="long_window"):
        validate_create_evidence(
            ready_evidence(
                parameters={"symbol": "SPY", "short_window": 50, "long_window": 20}
            )
        )


def test_build_snapshot_copies_explicit_candidate_parameters() -> None:
    snapshot = sample_snapshot()
    assert snapshot.strategy_name == "sma_trend_v1"
    assert snapshot.strategy_version == "v1"
    assert snapshot.symbol == "SPY"
    assert snapshot.parameters == {
        "symbol": "SPY",
        "short_window": 20,
        "long_window": 50,
    }
    assert snapshot.execution["model"] == "signal_on_completed_close_fill_next_open"
    assert snapshot.execution["slippage_bps"] == 5


def test_validate_approval_evidence_rejects_drift() -> None:
    snapshot = sample_snapshot()
    live = ready_evidence(
        parameters={"symbol": "SPY", "short_window": 21, "long_window": 50}
    )
    with pytest.raises(ValueError, match="evidence changed"):
        validate_approval_evidence(snapshot, live)
    with pytest.raises(ValueError, match="content hash"):
        validate_approval_evidence(
            snapshot, ready_evidence(dataset_content_sha256="new")
        )
    with pytest.raises(ValueError, match="candidate evidence"):
        validate_approval_evidence(
            snapshot,
            ready_evidence(training_backtest_id=uuid.uuid4()),
        )


def test_transition_table_and_replay() -> None:
    assert transition("draft", "approve_for_paper") == "approved_for_paper"
    assert transition("draft", "retire") == "retired"
    assert transition("approved_for_paper", "retire") == "retired"
    assert transition("approved_for_paper", "approve_for_paper") is None
    assert transition("retired", "retire") is None
    with pytest.raises(ValueError, match="invalid transition"):
        transition("retired", "approve_for_paper")


def test_assert_paper_deployable_only_for_approved() -> None:
    assert_paper_deployable("approved_for_paper")
    with pytest.raises(ValueError, match="not approved"):
        assert_paper_deployable("draft")
    with pytest.raises(ValueError, match="not approved"):
        assert_paper_deployable("retired")


def test_build_release_manifest_includes_research_inputs() -> None:
    snapshot = sample_snapshot(
        experiment_object_prefix="owners/u/experiments/e",
        selected_in_fold=True,
    )
    manifest = build_release_manifest(snapshot)
    assert manifest["schema_version"] == 1
    assert manifest["software_version"] == "0.1.0"
    assert manifest["strategy"] == "sma_trend_v1"
    assert manifest["dataset_content_sha256"] == "abc123"
    assert manifest["experiment_object_prefix"] == "owners/u/experiments/e"
    assert manifest["evidence"]["fold_number"] == 1
    assert manifest["evidence"]["candidate_ordinal"] == 0
    assert manifest["evidence"]["selected_in_fold"] is True


def test_parameters_digest_is_stable() -> None:
    first = {"symbol": "SPY", "short_window": 20, "long_window": 50}
    second = {"long_window": 50, "short_window": 20, "symbol": "SPY"}
    assert parameters_digest(first) == parameters_digest(second)


def test_build_execution_from_configuration() -> None:
    execution = build_execution(
        {"initial_cash": 100_000, "commission_bps": 1, "slippage_bps": 5}
    )
    assert execution["initial_cash"] == 100_000.0
    assert execution["commission_bps"] == 1.0


def test_validate_create_evidence_accepts_donchian_and_rsi() -> None:
    validate_create_evidence(
        ready_evidence(
            strategy_name="donchian_trend_v1",
            parameters={"symbol": "SPY", "entry_window": 20, "exit_window": 10},
        )
    )
    validate_create_evidence(
        ready_evidence(
            strategy_name="rsi_mean_reversion_v1",
            parameters={
                "symbol": "SPY",
                "period": 14,
                "oversold": 30,
                "overbought": 70,
            },
        )
    )
    with pytest.raises(ValueError, match="unsupported strategy"):
        validate_create_evidence(ready_evidence(strategy_name="unknown_v1"))
