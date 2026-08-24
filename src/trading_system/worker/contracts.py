from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class JobWorkflowInput:
    job_id: str
    resource_id: str


@dataclass(frozen=True, slots=True)
class JobFailureInput:
    job_id: str
    message: str
