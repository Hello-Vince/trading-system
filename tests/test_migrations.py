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
