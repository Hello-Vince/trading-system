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
    resolved_windows: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class FoldWorkflowInput:
    job_id: str
    resource_id: str
    fold_number: int


@dataclass(frozen=True, slots=True)
class PaperDispatchWorkflowInput:
    trigger: str = "scheduled"


@dataclass(frozen=True, slots=True)
class PaperDecisionWorkflowInput:
    deployment_id: str
    trigger: str
    execution_session: str
    job_id: str | None = None
    workflow_id: str | None = None
    cancelled: bool = False
