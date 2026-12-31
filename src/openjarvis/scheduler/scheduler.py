"""Task scheduler — cron/interval/once execution with background polling."""

from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from openjarvis.scheduler.store import SchedulerStore

logger = logging.getLogger(__name__)

# Event type strings (avoids editing core EventType enum)
SCHEDULER_TASK_START = "scheduler_task_start"
SCHEDULER_TASK_END = "scheduler_task_end"


@dataclass(slots=True)
class ScheduledTask:
    """A task scheduled for future or recurring execution."""

    id: str
    prompt: str
    schedule_type: str  # "cron" | "interval" | "once"
    schedule_value: str  # cron expression, interval seconds, ISO datetime
    context_mode: str = "isolated"
    status: str = "active"
    next_run: Optional[str] = None
    last_run: Optional[str] = None
    agent: str = "simple"
    tools: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to a plain dict for store persistence."""
        return {
            "id": self.id,
            "prompt": self.prompt,
            "schedule_type": self.schedule_type,
            "schedule_value": self.schedule_value,
            "context_mode": self.context_mode,
            "status": self.status,
            "next_run": self.next_run,
            "last_run": self.last_run,
            "agent": self.agent,
            "tools": self.tools,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> ScheduledTask:
        """Deserialize from a plain dict."""
        return cls(
            id=d["id"],
            prompt=d["prompt"],
            schedule_type=d["schedule_type"],
            schedule_value=d["schedule_value"],
            context_mode=d.get("context_mode", "isolated"),
            status=d.get("status", "active"),
            next_run=d.get("next_run"),
            last_run=d.get("last_run"),
            agent=d.get("agent", "simple"),
            tools=d.get("tools", ""),
            metadata=d.get("metadata", {}),
        )


def _now_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _is_reminder(task: ScheduledTask) -> bool:
    return bool((task.metadata or {}).get("reminder"))


def _result_text(raw: Any) -> str:
    """Return the text of an ``ask()`` result, raising if it reports an error."""
    if not isinstance(raw, dict):
        return str(raw)
    text = str(raw.get("content") or "")
    if raw.get("error"):
        raise RuntimeError(text or "Task failed")
    return text


class TaskScheduler:
    """Scheduler that polls for due tasks and executes them.

    Parameters
    ----------
    store:
        The persistence backend.
    system:
        Optional ``JarvisSystem`` instance for executing prompts.
    poll_interval:
        Seconds between poll cycles (default 60).
    bus:
        Optional event bus for publishing scheduler events.
    """

    def __init__(
        self,
        store: SchedulerStore,
        system: Any = None,
        *,
        poll_interval: int = 60,
        bus: Any = None,
    ) -> None:
        self._store = store
        self._system = system
        self._poll_interval = poll_interval
        self._bus = bus
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._reminder_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    # -- Public API ----------------------------------------------------------

    def attach_system(self, system: Any) -> None:
        """Set the system that runs prompts, once it has been built."""
        self._system = system

    def close(self) -> None:
        """Stop polling and release the database."""
        self.stop()
        with self._lock:
            self._store.close()

    def runs_after(self, run_id: int, limit: int = 50) -> List[Dict[str, Any]]:
        """Return finished runs newer than *run_id*, oldest first."""
        with self._lock:
            return self._store.runs_after(run_id, limit)

    def latest_run_id(self) -> int:
        """Return the id of the newest finished run, or 0."""
        with self._lock:
            return self._store.latest_run_id()

    def start(self) -> None:
        """Start polling, with reminders on a thread that no prompt can hold up."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._normalize_stored_times()
        self._thread = threading.Thread(
            target=self._poll_loop, args=(False,), daemon=True, name="jarvis-scheduler"
        )
        self._reminder_thread = threading.Thread(
            target=self._poll_loop, args=(True,), daemon=True, name="jarvis-reminders"
        )
        self._thread.start()
        self._reminder_thread.start()
        logger.info("Scheduler started (poll_interval=%ds)", self._poll_interval)

    def stop(self) -> None:
        """Signal the threads to stop and give running work a moment to finish."""
        self._stop_event.set()
        for thread in (self._reminder_thread, self._thread):
            if thread is not None:
                thread.join(timeout=5)
        self._thread = self._reminder_thread = None
        logger.info("Scheduler stopped")

    def create_task(
        self,
        prompt: str,
        schedule_type: str,
        schedule_value: str,
        **kwargs: Any,
    ) -> ScheduledTask:
        """Create and persist a new scheduled task.

        ``not_before`` (an aware datetime) is the earliest first run of a cron task.
        """
        task = ScheduledTask(
            id=uuid.uuid4().hex[:16],
            prompt=prompt,
            schedule_type=schedule_type,
            schedule_value=schedule_value,
            agent=kwargs.get("agent", "simple"),
            tools=kwargs.get("tools", ""),
            context_mode=kwargs.get("context_mode", "isolated"),
            metadata=kwargs.get("metadata", {}),
        )
        task.next_run = self._compute_next_run(task, kwargs.get("not_before"))
        with self._lock:
            self._store.save_task(task.to_dict())
        return task

    def list_tasks(self, *, status: Optional[str] = None) -> List[ScheduledTask]:
        """Return tasks, optionally filtered by *status*."""
        with self._lock:
            rows = self._store.list_tasks(status=status)
        return [ScheduledTask.from_dict(r) for r in rows]

    def pause_task(self, task_id: str) -> None:
        """Pause an active task."""
        with self._lock:
            d = self._store.get_task(task_id)
            if d is None:
                raise KeyError(f"Task not found: {task_id}")
            d["status"] = "paused"
            self._store.update_task(d)

    def resume_task(self, task_id: str) -> None:
        """Resume a paused task."""
        with self._lock:
            d = self._store.get_task(task_id)
            if d is None:
                raise KeyError(f"Task not found: {task_id}")
            d["status"] = "active"
            # Recompute next_run from now
            task = ScheduledTask.from_dict(d)
            task.next_run = self._compute_next_run(task)
            self._store.update_task(task.to_dict())

    def cancel_task(self, task_id: str) -> None:
        """Cancel a task (sets status to cancelled)."""
        with self._lock:
            d = self._store.get_task(task_id)
            if d is None:
                raise KeyError(f"Task not found: {task_id}")
            d["status"] = "cancelled"
            d["next_run"] = None
            self._store.update_task(d)

    # -- Background loop -----------------------------------------------------

    def _poll_loop(self, reminders: bool) -> None:
        """Poll for due reminders, or for due prompts, until stopped."""
        while not self._stop_event.is_set():
            try:
                self._poll_once(reminders)
            except Exception:
                logger.exception("Scheduler poll error")
            self._stop_event.wait(timeout=self._poll_interval)

    def _poll_once(self, reminders: bool) -> None:
        """Run every due reminder, or every due prompt.

        Prompts wait for a system: without one they would be used up by a dry run.
        """
        if not reminders and self._system is None:
            return
        with self._lock:
            due = self._store.get_due_tasks(_now_iso())
        for task in map(ScheduledTask.from_dict, due):
            if self._stop_event.is_set():
                return
            if _is_reminder(task) != reminders:
                continue
            try:
                if not self._claim(task):
                    continue
                if reminders:
                    self._publish_reminder(task)
                else:
                    self._execute_task(task)
            except Exception:
                logger.exception("Could not run task %s", task.id)

    def _claim(self, task: ScheduledTask) -> bool:
        """Reserve this run, so that no other poll or process repeats it.

        Returns ``False`` if the task was paused, cancelled or taken meanwhile. A
        prompt interrupted by a shutdown is not repeated: it may have acted already.
        Claiming a reminder also delivers it, which is just logging its text.
        """
        following = None
        if task.schedule_type != "once":
            following = self._compute_next_run(task)
        delivered = None
        if _is_reminder(task):
            delivered = {"result": task.prompt, "at": _now_iso()}
        with self._lock:
            return self._store.claim_run(task.id, task.next_run, following, delivered)

    def _publish_reminder(self, task: ScheduledTask) -> None:
        if self._bus is not None:
            self._bus.publish(
                SCHEDULER_TASK_END,
                {
                    "task_id": task.id,
                    "success": True,
                    "result": task.prompt,
                    "error": "",
                },
            )

    def _normalize_stored_times(self) -> None:
        """Convert one-time tasks saved by older versions, which kept any offset."""
        with self._lock:
            for d in self._store.list_tasks(status="active"):
                if d["schedule_type"] != "once" or d["last_run"] or not d["next_run"]:
                    continue
                try:
                    next_run = self._compute_next_run(ScheduledTask.from_dict(d))
                except (ValueError, KeyError):
                    logger.warning("Task %s has an unreadable time", d["id"])
                    continue
                if next_run != d["next_run"]:
                    self._store.update_task({**d, "next_run": next_run})

    def _execute_task(self, task: ScheduledTask) -> None:
        """Execute a single due task and log the result."""
        started_at = _now_iso()

        # Publish start event
        if self._bus is not None:
            self._bus.publish(
                SCHEDULER_TASK_START,
                {"task_id": task.id, "prompt": task.prompt},
            )

        success = False
        result_text = ""
        error_text = ""

        try:
            if self._system is not None:
                raw_tools = (
                    task.tools
                    if isinstance(task.tools, list)
                    else task.tools.split(",")
                )
                tools_list = (
                    [t.strip() for t in raw_tools if t.strip()] if task.tools else []
                )
                ask_kwargs: Dict[str, Any] = {
                    "agent": task.agent,
                    "tools": tools_list if tools_list else None,
                }
                meta = task.metadata or {}
                if meta.get("operator_id"):
                    ask_kwargs["system_prompt"] = meta.get("system_prompt", "")
                    ask_kwargs["operator_id"] = meta["operator_id"]
                result_text = _result_text(self._system.ask(task.prompt, **ask_kwargs))
            else:
                result_text = f"[dry-run] Would execute: {task.prompt}"
            success = True
        except Exception as exc:
            error_text = str(exc)
            logger.error("Task %s failed: %s", task.id, exc)

        finished_at = _now_iso()

        # Log the run
        with self._lock:
            self._store.log_run(
                task_id=task.id,
                started_at=started_at,
                finished_at=finished_at,
                success=success,
                result=result_text,
                error=error_text,
            )

            # Update task state
            d = self._store.get_task(task.id)
            if d is not None:
                d["last_run"] = finished_at
                if d["status"] == "active":
                    next_run = self._compute_next_run(ScheduledTask.from_dict(d))
                    d["next_run"] = next_run
                    if next_run is None:
                        d["status"] = "completed"
                self._store.update_task(d)

        # Publish end event
        if self._bus is not None:
            self._bus.publish(
                SCHEDULER_TASK_END,
                {
                    "task_id": task.id,
                    "success": success,
                    "result": result_text,
                    "error": error_text,
                },
            )

    def _compute_next_run(
        self, task: ScheduledTask, not_before: Optional[datetime] = None
    ) -> Optional[str]:
        """Compute the next run time for a task.

        Returns an ISO 8601 string, or ``None`` if the task should not run again.
        """
        now = datetime.now(timezone.utc)

        if task.schedule_type == "once":
            # If already run, no more runs
            if task.last_run is not None:
                return None
            return self.once_in_utc(
                task.schedule_value, str((task.metadata or {}).get("timezone") or "")
            )

        if task.schedule_type == "interval":
            seconds = float(task.schedule_value)
            next_time = now + timedelta(seconds=seconds)
            return next_time.isoformat()

        if task.schedule_type == "cron":
            timezone_name = str((task.metadata or {}).get("timezone") or "") or None
            if not_before is not None:
                now = max(now, not_before - timedelta(seconds=1))
            return self._compute_next_cron(task.schedule_value, now, timezone_name)

        return None

    @staticmethod
    def once_in_utc(value: str, timezone_name: str) -> str:
        """Convert a one-time ISO datetime to UTC.

        The store finds due tasks by comparing text, which is only right when
        every stored time has the same offset. A value without an offset is read
        in *timezone_name*, or on the machine's clock when that is not set.
        """
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None and timezone_name not in ("", "local"):
            moment = moment.replace(tzinfo=ZoneInfo(timezone_name))
        return moment.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _compute_next_cron(
        cron_expr: str,
        now: datetime,
        timezone_name: str | None = None,
    ) -> Optional[str]:
        """Compute the next run time from a cron expression.

        Evaluate in the configured IANA timezone, or on the machine's clock for
        ``"local"``, and persist the result in UTC.
        Missing cron support is fatal instead of silently changing semantics.
        """
        try:
            from croniter import croniter  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "croniter is required for cron schedules; reinstall OpenJarvis"
            ) from exc

        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        local = timezone_name == "local"
        zone = None if local else ZoneInfo(timezone_name or "UTC")
        # Step through wall-clock times. In the hour repeated in autumn, each one
        # then runs once, and one that maps to the past is skipped.
        upcoming = croniter(cron_expr, now.astimezone(zone).replace(tzinfo=None))
        while True:
            wall_clock = upcoming.get_next(datetime)
            moment = wall_clock if local else wall_clock.replace(tzinfo=zone)
            next_run = moment.astimezone(timezone.utc)
            if next_run > now:
                return next_run.isoformat()


__all__ = [
    "SCHEDULER_TASK_END",
    "SCHEDULER_TASK_START",
    "ScheduledTask",
    "TaskScheduler",
]
