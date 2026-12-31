"""Reminders: set by a tool, fired once at the right time, and delivered."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from openjarvis.scheduler.reminder_tool import SetReminderTool
from openjarvis.scheduler.runtime import bind_scheduler_tools, build_task_scheduler
from openjarvis.scheduler.scheduler import TaskScheduler
from openjarvis.scheduler.store import SchedulerStore
from openjarvis.scheduler.tools import ScheduleTaskTool

PARIS = "Europe/Paris"
PAST = "2026-01-01T00:00:00+00:00"


@pytest.fixture()
def store(tmp_path):
    s = SchedulerStore(tmp_path / "scheduler.db")
    yield s
    s.close()


@pytest.fixture()
def scheduler(store):
    return TaskScheduler(store, poll_interval=1)


@pytest.fixture()
def reminder(scheduler):
    tool = SetReminderTool()
    bind_scheduler_tools([tool], scheduler, timezone_name=PARIS)
    return tool


def wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def next_run(scheduler):
    (task,) = scheduler.list_tasks()
    return datetime.fromisoformat(task.next_run)


class TestSettingAReminder:
    def test_in_minutes(self, reminder, scheduler):
        result = reminder.execute(message="Call the vet", in_minutes=10)
        assert result.success, result.content
        delta = next_run(scheduler) - datetime.now(timezone.utc)
        assert timedelta(minutes=9.9) < delta <= timedelta(minutes=10)

    def test_the_reply_states_the_local_time_and_message(self, reminder):
        result = reminder.execute(message="Call", at="2099-06-15T17:00")
        assert "2099-06-15 17:00" in result.content
        assert "Call" in result.content

    def test_local_date_time_is_converted_to_utc(self, reminder, scheduler):
        reminder.execute(message="Call", at="2099-06-15T17:00")
        assert next_run(scheduler).isoformat() == "2099-06-15T15:00:00+00:00"

    def test_clock_time_already_past_today_means_tomorrow(self, reminder, scheduler):
        a_minute_ago = datetime.now(ZoneInfo(PARIS)) - timedelta(minutes=1)
        reminder.execute(message="Call", at=a_minute_ago.strftime("%H:%M"))
        assert next_run(scheduler) > datetime.now(timezone.utc)

    @pytest.mark.parametrize(
        ("repeat", "cron"),
        [
            ("daily", "30 8 * * *"),
            ("weekdays", "30 8 * * 1-5"),
            ("weekly", "30 8 * * 1"),
        ],
    )
    def test_repeating(self, reminder, scheduler, repeat, cron):
        # 2099-06-15 is a Monday.
        reminder.execute(message="Pills", at="2099-06-15T08:30", repeat=repeat)
        (task,) = scheduler.list_tasks()
        assert (task.schedule_type, task.schedule_value) == ("cron", cron)
        assert next_run(scheduler).astimezone(ZoneInfo(PARIS)).hour == 8

    @pytest.mark.parametrize(
        "params",
        [
            {},
            {"message": "x"},
            {"message": "", "in_minutes": 5},
            {"message": "x", "in_minutes": 0},
            {"message": "x", "in_minutes": -5},
            {"message": "x", "in_minutes": "soon"},
            {"message": "x", "in_minutes": float("inf")},
            {"message": "x", "in_minutes": 5, "at": "17:00"},
            {"message": "x", "at": "2020-01-01T10:00"},
            {"message": "x", "at": "teatime"},
            {"message": "x", "at": "17:00", "repeat": "hourly"},
            {"message": "x", "in_minutes": 5, "repeat": "daily"},
        ],
    )
    def test_bad_input_fails_and_stores_nothing(self, reminder, scheduler, params):
        result = reminder.execute(**params)
        assert result.success is False
        assert "NOT set" in result.content
        assert scheduler.list_tasks() == []

    def test_without_a_scheduler_it_says_so(self):
        result = SetReminderTool().execute(message="x", in_minutes=1)
        assert result.success is False
        assert "NOT set" in result.content


class TestFiring:
    def test_a_reminder_delivers_its_own_words_without_the_model(self, store):
        system = MagicMock()
        scheduler = TaskScheduler(store, system, poll_interval=1)
        scheduler.create_task("Call the vet", "once", PAST, metadata={"reminder": True})
        scheduler._poll_once()
        (run,) = scheduler.runs_after(0)
        assert (run["result"], run["reminder"]) == ("Call the vet", True)
        system.ask.assert_not_called()

    def test_a_one_time_task_runs_once_with_the_real_result_shape(self, store):
        # JarvisSystem.ask() returns a dict. Logging it as is raised, so the task
        # was never marked done and ran again on every poll.
        system = MagicMock()
        system.ask.return_value = {"content": "Sunny", "tool_results": []}
        scheduler = TaskScheduler(store, system, poll_interval=1)
        task = scheduler.create_task("Weather?", "once", PAST)
        scheduler._poll_once()
        scheduler._poll_once()
        assert system.ask.call_count == 1
        assert store.get_task(task.id)["status"] == "completed"
        assert [r["result"] for r in scheduler.runs_after(0)] == ["Sunny"]

    def test_an_error_result_is_recorded_as_a_failure(self, store):
        system = MagicMock()
        system.ask.return_value = {"content": "Unknown agent: x", "error": True}
        scheduler = TaskScheduler(store, system, poll_interval=1)
        scheduler.create_task("Weather?", "once", PAST)
        scheduler._poll_once()
        (run,) = scheduler.runs_after(0)
        assert run["success"] is False
        assert "Unknown agent" in run["error"]

    def test_reminders_are_not_held_up_by_a_slow_task(self, store):
        order = []
        system = MagicMock()
        system.ask.side_effect = lambda *a, **k: order.append("task") or "done"
        bus = MagicMock()
        bus.publish.side_effect = lambda kind, data: (
            order.append("reminder")
            if kind == "scheduler_task_end" and data["result"] == "Call"
            else None
        )
        scheduler = TaskScheduler(store, system, poll_interval=1, bus=bus)
        scheduler.create_task("slow", "once", PAST)
        scheduler.create_task("Call", "once", PAST, metadata={"reminder": True})
        scheduler._poll_once()
        assert order == ["reminder", "task"]

    def test_a_task_cancelled_while_running_stays_cancelled(self, store):
        scheduler = TaskScheduler(store, None, poll_interval=1)
        task = scheduler.create_task("x", "interval", "60")
        system = MagicMock()
        system.ask.side_effect = lambda *a, **k: scheduler.cancel_task(task.id) or "ok"
        scheduler.attach_system(system)
        scheduler._execute_task(task)
        saved = store.get_task(task.id)
        assert (saved["status"], saved["next_run"]) == ("cancelled", None)

    def test_the_background_loop_fires_a_due_reminder(self, reminder, scheduler):
        reminder.execute(message="Now", in_minutes=0.001)
        scheduler.start()
        try:
            assert wait_until(lambda: scheduler.runs_after(0))
        finally:
            scheduler.stop()
        assert scheduler.runs_after(0)[0]["result"] == "Now"

    def test_a_reminder_missed_while_off_fires_after_a_restart(self, tmp_path):
        path = tmp_path / "s.db"
        first = SchedulerStore(path)
        TaskScheduler(first).create_task(
            "Missed", "once", PAST, metadata={"reminder": True}
        )
        first.close()
        second = SchedulerStore(path)
        scheduler = TaskScheduler(second, poll_interval=1)
        scheduler._poll_once()
        assert scheduler.runs_after(0)[0]["result"] == "Missed"
        second.close()


class TestTimeZones:
    def test_an_offset_is_stored_in_utc(self, scheduler):
        task = scheduler.create_task("x", "once", "2099-01-15T17:40:00+01:00")
        assert task.next_run == "2099-01-15T16:40:00+00:00"

    def test_a_negative_offset_is_not_due_early(self, scheduler, store):
        ahead = datetime.now(timezone(timedelta(hours=-5))) + timedelta(hours=1)
        scheduler.create_task("x", "once", ahead.isoformat())
        assert store.get_due_tasks(datetime.now(timezone.utc).isoformat()) == []

    def test_a_time_without_offset_uses_the_task_zone(self, scheduler):
        task = scheduler.create_task(
            "x", "once", "2099-06-15T17:00", metadata={"timezone": PARIS}
        )
        assert task.next_run == "2099-06-15T15:00:00+00:00"

    def test_a_daily_reminder_keeps_its_local_hour_across_dst(self):
        # Paris moves from UTC+1 to UTC+2 on 2027-03-28.
        for day, utc_hour in ((26, 7), (29, 6)):
            now = datetime(2027, 3, day, 12, tzinfo=timezone.utc)
            run = TaskScheduler._compute_next_cron("0 8 * * *", now, PARIS)
            assert datetime.fromisoformat(run).hour == utc_hour

    def test_local_cron_follows_the_machine_clock(self):
        now = datetime.now(timezone.utc)
        run = TaskScheduler._compute_next_cron("0 8 * * *", now, "local")
        local = datetime.fromisoformat(run).astimezone()
        assert (local.hour, local.minute) == (8, 0)


class TestScheduleTaskLimits:
    @pytest.fixture()
    def tool(self, scheduler):
        tool = ScheduleTaskTool()
        served = [tool, SimpleNamespace(spec=SimpleNamespace(name="web_search"))]
        bind_scheduler_tools(
            served, scheduler, timezone_name=PARIS, agent_name="orchestrator"
        )
        return tool

    def run(self, tool, **extra):
        return tool.execute(
            prompt="News", schedule_type="cron", schedule_value="0 8 * * *", **extra
        )

    def test_it_cannot_grant_itself_a_tool(self, tool, scheduler):
        result = self.run(tool, tools="web_search,shell_exec")
        assert result.success is False
        assert "shell_exec" in result.content
        assert scheduler.list_tasks() == []

    def test_it_cannot_switch_to_another_agent(self, tool, scheduler):
        assert self.run(tool, agent="openhands").success is False
        assert scheduler.list_tasks() == []

    def test_an_allowed_tool_is_accepted(self, tool, scheduler):
        assert self.run(tool, tools="web_search").success
        assert scheduler.list_tasks()[0].tools == "web_search"

    def test_it_defaults_to_the_serving_agent_and_local_time(self, tool, scheduler):
        assert self.run(tool).success
        (task,) = scheduler.list_tasks()
        assert task.agent == "orchestrator"
        assert task.metadata["timezone"] == PARIS


class TestRuntime:
    def config(self, tmp_path, enabled):
        return SimpleNamespace(
            scheduler=SimpleNamespace(
                enabled=enabled, poll_interval=1, db_path=str(tmp_path / "x.db")
            )
        )

    def test_disabled_builds_nothing(self, tmp_path):
        assert build_task_scheduler(self.config(tmp_path, False)) is None
        assert not (tmp_path / "x.db").exists()

    def test_enabled_uses_the_configured_database(self, tmp_path):
        scheduler = build_task_scheduler(self.config(tmp_path, True))
        scheduler.create_task("x", "interval", "60")
        assert (tmp_path / "x.db").exists()
        scheduler.close()

    def test_close_stops_the_thread_and_releases_the_database(self, tmp_path):
        scheduler = build_task_scheduler(self.config(tmp_path, True))
        scheduler.start()
        scheduler.close()
        assert scheduler._thread is None
        (tmp_path / "x.db").unlink()

    def test_runs_after_returns_only_newer_runs(self, scheduler):
        for text in ("a", "b"):
            scheduler.create_task(text, "once", PAST, metadata={"reminder": True})
        scheduler._poll_once()
        runs = scheduler.runs_after(0)
        assert [r["result"] for r in runs] == ["a", "b"]
        assert [r["result"] for r in scheduler.runs_after(runs[0]["id"])] == ["b"]
        assert scheduler.latest_run_id() == runs[-1]["id"]
