"""Wire the task scheduler into a running server."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Optional

from openjarvis.core.paths import get_config_dir
from openjarvis.scheduler.scheduler import TaskScheduler
from openjarvis.scheduler.store import SchedulerStore


def build_task_scheduler(config: Any, bus: Any = None) -> Optional[TaskScheduler]:
    """Return the configured scheduler, not yet started, or ``None`` if disabled."""
    if not config.scheduler.enabled:
        return None
    db_path = (
        Path(config.scheduler.db_path).expanduser()
        if config.scheduler.db_path
        else get_config_dir() / "scheduler.db"
    )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return TaskScheduler(
        SchedulerStore(db_path), poll_interval=config.scheduler.poll_interval, bus=bus
    )


def bind_scheduler_tools(
    tools: Iterable[Any],
    scheduler: TaskScheduler,
    *,
    timezone_name: str = "",
    agent_name: str = "",
) -> None:
    """Give the scheduling tools in *tools* the live scheduler and its limits.

    A scheduled task may only use the tools and the agent being served. Without
    that, text injected into a web page or an email could schedule a task with
    ``shell_exec``, which the assistant itself does not have.
    """
    tools = list(tools)
    names = frozenset(tool.spec.name for tool in tools)
    for tool in tools:
        if not hasattr(tool, "_scheduler"):
            continue
        tool._scheduler = scheduler
        if hasattr(tool, "_timezone"):
            tool._timezone = timezone_name
        if hasattr(tool, "_allowed_tools"):
            tool._allowed_tools = names
            tool._default_agent = agent_name or "simple"


__all__ = ["bind_scheduler_tools", "build_task_scheduler"]
