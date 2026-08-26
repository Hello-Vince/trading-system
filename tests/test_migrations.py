from __future__ import annotations

import subprocess
from pathlib import Path


def test_migration_upgrade_sql_contains_walk_forward_tables() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "upgrade", "head", "--sql"],
        cwd=root,
        text=True,
    )
    assert "experiment_folds" in output
    assert "experiment_fold_candidates" in output
    assert "validation_mode" in output


def test_migration_downgrade_sql_drops_walk_forward_tables() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "downgrade", "0004:0003", "--sql"],
        cwd=root,
        text=True,
    )
    assert "DROP TABLE experiment_fold_candidates" in output
    assert "DROP TABLE experiment_folds" in output


def test_migration_upgrade_sql_contains_strategy_release_tables() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "upgrade", "head", "--sql"],
        cwd=root,
        text=True,
    )
    assert "strategy_releases" in output
    assert "strategy_release_events" in output


def test_migration_downgrade_sql_drops_strategy_release_tables() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "downgrade", "0005:0004", "--sql"],
        cwd=root,
        text=True,
    )
    assert "DROP TABLE strategy_release_events" in output
    assert "DROP TABLE strategy_releases" in output


def test_migration_upgrade_sql_contains_paper_trading_tables() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "upgrade", "head", "--sql"],
        cwd=root,
        text=True,
    )
    assert "paper_deployments" in output
    assert "trading_decisions" in output
    assert "order_intents" in output
    assert "broker_orders" in output
    assert "broker_order_events" in output


def test_migration_downgrade_sql_drops_paper_trading_tables() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "downgrade", "0006:0005", "--sql"],
        cwd=root,
        text=True,
    )
    assert "DROP TABLE broker_order_events" in output
    assert "DROP TABLE broker_orders" in output
    assert "DROP TABLE order_intents" in output
    assert "DROP TABLE trading_decisions" in output
    assert "DROP TABLE paper_deployments" in output


def test_migration_upgrade_sql_contains_paper_daily_workflow_fields() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "upgrade", "head", "--sql"],
        cwd=root,
        text=True,
    )
    assert "paper_deployment_events" in output
    assert "ck_trading_decisions_trigger" in output
    assert "ck_trading_decisions_no_trade_reason" in output
    assert "state IN ('paused', 'active')" in output


def test_migration_downgrade_sql_drops_paper_daily_workflow_fields() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "downgrade", "0007:0006", "--sql"],
        cwd=root,
        text=True,
    )
    assert "DROP TABLE paper_deployment_events" in output
    assert "ALTER TABLE trading_decisions DROP COLUMN trigger" in output
    assert "ALTER TABLE trading_decisions DROP COLUMN no_trade_reason" in output


def test_migration_upgrade_sql_contains_risk_engine_tables() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "upgrade", "head", "--sql"],
        cwd=root,
        text=True,
    )
    assert "risk_policies" in output
    assert "risk_evaluations" in output
    assert "risk_evaluation_rules" in output
    assert "kill_switch" in output
    assert "kill_switch_engaged" in output or "risk_denied" in output


def test_migration_downgrade_sql_drops_risk_engine_tables() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "downgrade", "0008:0007", "--sql"],
        cwd=root,
        text=True,
    )
    assert "DROP TABLE risk_audit_events" in output
    assert "DROP TABLE risk_evaluation_rules" in output
    assert "DROP TABLE risk_evaluations" in output
    assert "DROP TABLE kill_switch" in output
    assert "DROP TABLE risk_policies" in output


def test_migration_upgrade_sql_contains_operational_readiness() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "upgrade", "head", "--sql"],
        cwd=root,
        text=True,
    )
    assert "operational_alerts" in output
    assert "last_reconciled_at" in output
    assert "uq_operational_alerts_fingerprint" in output


def test_migration_downgrade_sql_drops_operational_readiness() -> None:
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        ["uv", "run", "alembic", "downgrade", "0009:0008", "--sql"],
        cwd=root,
        text=True,
    )
    assert "DROP TABLE operational_alerts" in output
    assert "DROP COLUMN last_reconciled_at" in output or (
        "ALTER TABLE paper_deployments DROP COLUMN last_reconciled_at" in output
    )
