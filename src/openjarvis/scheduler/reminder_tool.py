"""The ``set_reminder`` tool: show the user a message at a given time."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.prompt.time_context import resolve_timezone
from openjarvis.tools._stubs import BaseTool, ToolSpec

_REPEAT_DAYS = {"daily": "*", "weekdays": "1-5", "weekly": None}
_CLOCK = re.compile(r"(\d{1,2}):(\d{2})")
_MAX_MINUTES = 5 * 366 * 24 * 60


def _parse_minutes(value: Any) -> float:
    try:
        minutes = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"in_minutes must be a number, got {value!r}") from None
    if not math.isfinite(minutes) or not 0 < minutes <= _MAX_MINUTES:
        raise ValueError("in_minutes must be greater than 0 and within 5 years")
    return minutes


def _parse_at(value: str, zone_name: Optional[str]) -> datetime:
    """Read ``HH:MM`` or an ISO date-time as the user's local time."""

    def localize(moment: datetime) -> datetime:
        if moment.tzinfo is not None:
            return moment
        if zone_name:
            return moment.replace(tzinfo=ZoneInfo(zone_name))
        return moment.astimezone()

    now = datetime.now(timezone.utc)
    clock = _CLOCK.fullmatch(value.strip())
    try:
        if clock is None:
            moment = localize(datetime.fromisoformat(value.strip()))
        else:
            local_now = now.astimezone(ZoneInfo(zone_name) if zone_name else None)
            today = local_now.replace(
                hour=int(clock[1]),
                minute=int(clock[2]),
                second=0,
                microsecond=0,
                tzinfo=None,
            )
            moment = localize(today)
            if moment <= now:
                moment = localize(today + timedelta(days=1))
    except ValueError:
        raise ValueError(
            f"at must be HH:MM or YYYY-MM-DDTHH:MM, got {value!r}"
        ) from None
    if moment <= now:
        raise ValueError(f"{value} is in the past")
    return moment


@ToolRegistry.register("set_reminder")
class SetReminderTool(BaseTool):
    """Remind the user of something at a given time."""

    tool_id = "set_reminder"
    _scheduler: Optional[Any] = None
    _timezone: str = ""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="set_reminder",
            description=(
                "Remind the user of something later. Always call this when the "
                "user asks to be reminded; saving a memory does not remind them. "
                "Give either in_minutes or at, never both."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "What to remind the user of.",
                    },
                    "in_minutes": {
                        "type": "number",
                        "description": (
                            "Minutes from now, for 'in 10 minutes' or 'in 2 hours'."
                        ),
                    },
                    "at": {
                        "type": "string",
                        "description": (
                            "The user's local time: HH:MM for the next time the "
                            "clock shows it, or YYYY-MM-DDTHH:MM for another day."
                        ),
                    },
                    "repeat": {
                        "type": "string",
                        "enum": sorted(_REPEAT_DAYS),
                        "description": (
                            "Only for a repeating reminder. Needs at. "
                            "Omit for a one-time reminder."
                        ),
                    },
                },
                "required": ["message"],
            },
            category="scheduler",
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            content = self._set(params)
        except Exception as exc:
            return ToolResult(
                tool_name="set_reminder",
                content=f"The reminder was NOT set: {exc}. Tell the user.",
                success=False,
            )
        return ToolResult(tool_name="set_reminder", content=content, success=True)

    def _set(self, params: dict) -> str:
        if self._scheduler is None:
            raise RuntimeError("the scheduler is not running")
        message = str(params.get("message") or "").strip()
        minutes = params.get("in_minutes")
        at = str(params.get("at") or "").strip()
        repeat = str(params.get("repeat") or "").strip().lower()
        if not message:
            raise ValueError("message is missing")
        if (minutes is None) == (not at):
            raise ValueError("give either in_minutes or at")
        if repeat and repeat not in _REPEAT_DAYS:
            raise ValueError(f"repeat must be one of {', '.join(sorted(_REPEAT_DAYS))}")
        if repeat and not at:
            raise ValueError("a repeating reminder needs at")

        zone_name, _ = resolve_timezone(self._timezone)
        if at:
            moment = _parse_at(at, zone_name)
        else:
            moment = datetime.now(timezone.utc) + timedelta(
                minutes=_parse_minutes(minutes)
            )
        local = moment.astimezone(ZoneInfo(zone_name) if zone_name else None)

        if repeat:
            days = _REPEAT_DAYS[repeat] or str(local.isoweekday() % 7)
            schedule = ("cron", f"{local.minute} {local.hour} * * {days}")
        else:
            schedule = ("once", moment.isoformat())
        task = self._scheduler.create_task(
            message,
            *schedule,
            metadata={"reminder": True, "timezone": zone_name or "local"},
        )
        first = datetime.fromisoformat(task.next_run).astimezone(local.tzinfo)
        when = f"{first:%A %Y-%m-%d %H:%M}"
        repeats = f", repeating {repeat}" if repeat else ""
        return f"Reminder set for {when}{repeats}: {message} (task_id {task.id})"


__all__ = ["SetReminderTool"]
