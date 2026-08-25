from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class JobWorkflowInput:
    job_id: str
    resource_id: str


@dataclass(frozen=True, slots=True)
class JobFailureInput:
    job_id: str
    message: str


@dataclass(frozen=True, slots=True)
class ExperimentFinalizeInput:
    job_id: str
    resource_id: str
    resolved_windows: dict[str, Any]
