from __future__ import annotations

from typing import Any, Literal, cast

from fastapi import APIRouter, HTTPException, Query, status

from trading_system.api.dependencies import CurrentUser, SessionDep
from trading_system.api.schemas import OperationalAlertResponse
from trading_system.application.observability import (
    collect_operational_metrics,
    list_operational_alerts,
)
from trading_system.infrastructure.models import OperationalAlertRecord

router = APIRouter(prefix="/ops", tags=["ops"])


def alert_response(record: OperationalAlertRecord) -> OperationalAlertResponse:
    return OperationalAlertResponse(
        id=record.id,
        kind=cast(
            Literal[
                "stale_data",
                "broker_outage",
                "failed_reconciliation",
                "position_drift",
                "kill_switch_engaged",
            ],
            record.kind,
        ),
        severity=cast(Literal["warning", "critical"], record.severity),
        deployment_id=record.deployment_id,
        as_of_session=record.as_of_session,
        fingerprint=record.fingerprint,
        detail=dict(record.detail),
        created_at=record.created_at,
    )


@router.get("/metrics")
async def get_metrics(user: CurrentUser, session: SessionDep) -> dict[str, Any]:
    return await collect_operational_metrics(session, owner_id=user.id)


@router.get("/alerts", response_model=list[OperationalAlertResponse])
async def get_alerts(
    user: CurrentUser,
    session: SessionDep,
    kind: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[OperationalAlertResponse]:
    allowed = {
        "stale_data",
        "broker_outage",
        "failed_reconciliation",
        "position_drift",
        "kill_switch_engaged",
    }
    if kind is not None and kind not in allowed:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid alert kind")
    records = await list_operational_alerts(
        session, owner_id=user.id, kind=kind, limit=limit
    )
    return [alert_response(record) for record in records]
