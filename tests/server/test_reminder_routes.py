"""The web UI polls this endpoint to show reminders that fired."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from openjarvis.scheduler.scheduler import TaskScheduler  # noqa: E402
from openjarvis.scheduler.store import SchedulerStore  # noqa: E402
from openjarvis.server.app import create_app  # noqa: E402

PAST = "2026-01-01T00:00:00+00:00"


@pytest.fixture()
def engine():
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    engine.list_models.return_value = ["m"]
    return engine


@pytest.fixture()
def scheduler(tmp_path):
    return TaskScheduler(SchedulerStore(tmp_path / "s.db"), poll_interval=1)


def fire(scheduler, text):
    scheduler.create_task(text, "once", PAST, metadata={"reminder": True})
    scheduler._poll_once(reminders=True)


def test_a_client_gets_only_what_fired_after_its_position(engine, scheduler):
    fire(scheduler, "old")
    client = TestClient(create_app(engine, "m", task_scheduler=scheduler))

    first = client.get("/v1/reminders/fired").json()
    assert first["available"] is True
    assert first["items"] == []

    fire(scheduler, "Call the vet")
    body = client.get(f"/v1/reminders/fired?after={first['latest']}").json()
    assert [(i["result"], i["reminder"]) for i in body["items"]] == [
        ("Call the vet", True)
    ]
    assert body["latest"] == body["items"][-1]["id"]


def test_without_a_scheduler_it_reports_unavailable(engine):
    client = TestClient(create_app(engine, "m"))
    assert client.get("/v1/reminders/fired?after=0").json() == {
        "available": False,
        "latest": 0,
        "items": [],
    }


def test_the_api_key_protects_reminders(engine, scheduler):
    client = TestClient(create_app(engine, "m", task_scheduler=scheduler, api_key="k"))
    assert client.get("/v1/reminders/fired").status_code == 401


def test_shutdown_stops_the_scheduler(engine, scheduler):
    scheduler.start()
    with TestClient(create_app(engine, "m", task_scheduler=scheduler)):
        assert scheduler._thread.is_alive()
    assert scheduler._thread is None
