"""Deliver fired reminders and finished scheduled tasks to the web UI."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from fastapi import APIRouter, Request

router = APIRouter(prefix="/v1/reminders", tags=["reminders"])


@router.get("/fired")
async def fired_reminders(
    request: Request, after: Optional[int] = None
) -> Dict[str, Any]:
    """Return runs newer than *after*; without it, only the current position.

    A new client starts from ``latest`` instead of replaying the whole history.
    """
    scheduler = getattr(request.app.state, "task_scheduler", None)
    if scheduler is None:
        return {"available": False, "latest": 0, "items": []}
    latest = await asyncio.to_thread(scheduler.latest_run_id)
    items = (
        [] if after is None else await asyncio.to_thread(scheduler.runs_after, after)
    )
    return {"available": True, "latest": latest, "items": items}
