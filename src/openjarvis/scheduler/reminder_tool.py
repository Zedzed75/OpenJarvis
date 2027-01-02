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
from openjarvis.prompt.user_text import recent_user_text
from openjarvis.tools._stubs import BaseTool, ToolSpec

_REPEAT_DAYS = {"daily": "*", "weekdays": "1-5", "weekly": None}
# The model passes on the user's own words, so English and French are both read.
_WEEKDAYS = {
    name: index
    for names in (
        "monday tuesday wednesday thursday friday saturday sunday",
        "lundi mardi mercredi jeudi vendredi samedi dimanche",
    )
    for index, name in enumerate(names.split())
}
_TONIGHT = ("tonight", "ce soir")
_TODAY = ("today", "aujourd'hui", *_TONIGHT)
_TOMORROW = ("tomorrow", "demain")
_CLOCK = re.compile(
    rf"(?:(?:(?P<next>next)|this|on)\s+)?"
    rf"(?:(?P<day>{'|'.join((*_TODAY, *_TOMORROW, *_WEEKDAYS))})\s+)?"
    rf"(?:(?:at|à)\s+)?"
    rf"(?P<hour>\d{{1,2}})(?P<sep>[:h])?(?P<minute>(?<=[:h])\d{{2}})?"
    rf"\s*(?P<half>am|pm)?",
    re.IGNORECASE,
)
# Checked against what the user wrote: the model takes a lone day name for a weekly
# reminder, and makes up a delay when no time was given.
_REPEAT_WORDS = re.compile(
    r"\b(?:every\s?(?:day)?|each|(?:dai|week|night)ly|week(?:days|ends)|always|"
    r"recurring|repeat\w*|(?:once|twice|times)\s+an?\s+(?:day|week)|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)days|"
    r"\w+day\s+(?:to|through)\s+\w+day|chaque|tou(?:s|t|tes)\s+les|"
    r"par\s+(?:jour|semaine)|du\s+\w+di\s+au\s+\w+|quotidien\w*|journali\w*|"
    r"hebdo\w*)\b",
    re.IGNORECASE,
)
_DELAY_WORDS = re.compile(
    r"\d|\b(?:an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"\w+teen|twenty|thirty|forty|fifty|sixty|ninety|few|half|quarter|soon|shortly|"
    r"later|sec(?:ond)?s?|min(?:ute)?s?|h(?:ou)?rs?|noon|midnight|today|tonight|"
    r"tomorrow|morning|afternoon|evening|\w+day|une?|deux|trois|quatre|cinq|sept|"
    r"huit|neuf|dix|onze|douze|quinze|vingt|trente|quarante|demi\w*|quart|"
    r"bient[oô]t|tard|peu|instants?|secondes?|heures?|midi|minuit|matin|soir|"
    r"demain|(?:lun|mar|mercre|jeu|vendre|same)di|dimanche)\b",
    re.IGNORECASE,
)
_MAX_MINUTES = 5 * 366 * 24 * 60


def _parse_minutes(value: Any, name: str = "in_minutes") -> float:
    try:
        minutes = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number, got {value!r}") from None
    if not math.isfinite(minutes) or not 0 < minutes <= _MAX_MINUTES:
        raise ValueError(f"{name} must be greater than 0 and within 5 years")
    return minutes


def _clock_time(clock: re.Match, lone_hour: bool = False) -> tuple[int, int]:
    """Return the 24-hour time in *clock*, raising ``ValueError`` if unclear."""
    hour, half = int(clock["hour"]), (clock["half"] or "").lower()
    day = (clock["day"] or "").lower()
    if clock["sep"] == ":" and clock["minute"] is None:
        raise ValueError("minutes are missing")
    if not (clock["sep"] or half or day or lone_hour):
        raise ValueError("a lone number is not a time")
    if half:
        if not 1 <= hour <= 12:
            raise ValueError("not a 12-hour time")
        hour = hour % 12 + (12 if half == "pm" else 0)
    elif day in _TONIGHT and 5 <= hour < 12:
        hour += 12
    elif day in _TONIGHT and hour == 12:
        hour = 0
    return hour, int(clock["minute"] or 0)


def _parse_at(
    value: str, zone_name: Optional[str], lone_hour: bool = False
) -> datetime:
    """Read ``[day] HH:MM`` or an ISO date-time as the user's local time.

    Days are taken by name because the model is unreliable at working out dates.
    *lone_hour* accepts "8" for 08:00.
    """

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
            day = (clock["day"] or "").lower()
            hour, minute = _clock_time(clock, lone_hour)
            first = local_now.replace(
                hour=hour,
                minute=minute,
                second=0,
                microsecond=0,
                tzinfo=None,
            )
            if day in _TOMORROW:
                first += timedelta(days=1)
            elif day in _TONIGHT and hour < 5 <= local_now.hour:
                first += timedelta(days=1)  # after midnight
            elif day in _WEEKDAYS:
                ahead = (_WEEKDAYS[day] - first.weekday()) % 7
                first += timedelta(days=ahead or (7 if clock["next"] else 0))
            moment = localize(first)
            if moment <= now and day not in _TODAY:
                moment = localize(first + timedelta(days=7 if day else 1))
    except ValueError:
        raise ValueError(
            "at must be HH:MM, a day and HH:MM such as 'monday 17:00', "
            f"or YYYY-MM-DDTHH:MM, got {value!r}"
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
                            "Minutes from now, for 'in 10 minutes' or 'in 2 hours'. "
                            "Not for '15 minutes before' an event: give at and "
                            "minutes_before."
                        ),
                    },
                    "minutes_before": {
                        "type": "number",
                        "description": (
                            "Only for a reminder ahead of an event, such as '15 "
                            "minutes before my meeting'. at is then the time of "
                            "the event itself, without subtracting anything."
                        ),
                    },
                    "at": {
                        "type": "string",
                        "description": (
                            "The exact local time the user said, never earlier: "
                            "'at 10' is 10:00. HH:MM for the next time the "
                            "clock shows it, 'today HH:MM', 'tomorrow HH:MM', or "
                            "a day name such as 'monday 17:00'. Do not work out the "
                            "date yourself. Only when the user names a date, use "
                            "YYYY-MM-DDTHH:MM."
                        ),
                    },
                    "repeat": {
                        "type": "string",
                        "enum": sorted(_REPEAT_DAYS),
                        "description": (
                            "Only when the user says every, each, daily or weekly. "
                            "'on Wednesday' and 'next Wednesday' are one time: "
                            "omit repeat. Needs at."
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
        # 0 is how the model sometimes says "no lead time".
        before = params.get("minutes_before") or None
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
        written = recent_user_text()
        # Not an error: asked to try again, the model may claim success instead.
        once = bool(repeat and written and not _REPEAT_WORDS.search(written))
        if once:
            repeat = ""
        if minutes is not None and written and not _DELAY_WORDS.search(written):
            raise ValueError("the user did not say when. Ask them")
        if before is not None and not at:
            raise ValueError("minutes_before needs at, the time of the event")

        zone_name, _ = resolve_timezone(self._timezone)
        if at:
            moment = event = _parse_at(at, zone_name, lone_hour=bool(repeat or once))
            if before is not None:
                moment -= timedelta(minutes=_parse_minutes(before, "minutes_before"))
                if repeat == "weekdays" and moment.date() != event.date():
                    raise ValueError("minutes_before reaches into the previous day")
                if moment <= datetime.now(timezone.utc):
                    raise ValueError(f"{before} minutes before {at} is in the past")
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
            not_before=moment.replace(second=0, microsecond=0),
            metadata={"reminder": True, "timezone": zone_name or "local"},
        )
        first = datetime.fromisoformat(task.next_run).astimezone(local.tzinfo)
        when = f"{first:%A %Y-%m-%d %H:%M}"
        repeats = f", repeating {repeat}" if repeat else ""
        if once:
            repeats = ", one time only because the user did not ask to repeat it"
        return f"Reminder set for {when}{repeats}: {message} (task_id {task.id})"


__all__ = ["SetReminderTool"]
