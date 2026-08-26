from __future__ import annotations

import structlog
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleCalendarSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleRange,
    ScheduleSpec,
    ScheduleState,
    ScheduleUpdate,
)

from trading_system.config import Settings
from trading_system.worker.contracts import PaperDispatchWorkflowInput
from trading_system.worker.workflows import PaperDailyDispatchWorkflow

PAPER_DISPATCH_SCHEDULE_ID = "paper-daily-dispatch"

logger = structlog.get_logger(__name__)


def _dispatch_schedule(settings: Settings) -> Schedule:
    return Schedule(
        action=ScheduleActionStartWorkflow(
            PaperDailyDispatchWorkflow.run,
            PaperDispatchWorkflowInput(trigger="scheduled"),
            id="paper-daily-dispatch-run",
            task_queue=settings.temporal_task_queue,
        ),
        spec=ScheduleSpec(
            calendars=[
                ScheduleCalendarSpec(
                    hour=[ScheduleRange(settings.paper_daily_schedule_hour)],
                    minute=[ScheduleRange(settings.paper_daily_schedule_minute)],
                    day_of_week=[
                        ScheduleRange(1),
                        ScheduleRange(2),
                        ScheduleRange(3),
                        ScheduleRange(4),
                        ScheduleRange(5),
                    ],
                )
            ],
            time_zone_name="America/New_York",
        ),
        policy=SchedulePolicy(
            overlap=ScheduleOverlapPolicy.SKIP,
        ),
        state=ScheduleState(note="Automatic weekday paper dispatch"),
    )


async def ensure_paper_dispatch_schedule(
    client: Client,
    settings: Settings,
) -> None:
    if settings.trading_mode != "paper":
        try:
            handle = client.get_schedule_handle(PAPER_DISPATCH_SCHEDULE_ID)
            await handle.pause(note="trading disabled")
        except Exception:
            pass
        return

    schedule = _dispatch_schedule(settings)
    try:
        handle = client.get_schedule_handle(PAPER_DISPATCH_SCHEDULE_ID)
        await handle.update(lambda _: ScheduleUpdate(schedule=schedule))
        await handle.unpause(note="trading enabled")
    except Exception:
        await client.create_schedule(PAPER_DISPATCH_SCHEDULE_ID, schedule)
    logger.info(
        "paper_schedule.ready",
        schedule_id=PAPER_DISPATCH_SCHEDULE_ID,
        hour=settings.paper_daily_schedule_hour,
        minute=settings.paper_daily_schedule_minute,
    )
