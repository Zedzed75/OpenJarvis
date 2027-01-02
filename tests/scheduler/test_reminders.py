"""Reminders: set by a tool, fired once at the right time, and delivered."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from openjarvis.agents._stubs import AgentContext
from openjarvis.core.types import Conversation, Message, Role, ToolCall
from openjarvis.prompt.time_context import (
    reset_request_timezone,
    set_request_timezone,
)
from openjarvis.prompt.user_text import user_text_for_tools
from openjarvis.scheduler import reminder_tool
from openjarvis.scheduler import store as store_module
from openjarvis.scheduler.reminder_tool import SetReminderTool
from openjarvis.scheduler.runtime import bind_scheduler_tools, build_task_scheduler
from openjarvis.scheduler.scheduler import TaskScheduler
from openjarvis.scheduler.store import SchedulerStore
from openjarvis.scheduler.tools import ListScheduledTasksTool, ScheduleTaskTool
from openjarvis.tools._stubs import ToolExecutor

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


def poll(scheduler):
    scheduler._poll_once(reminders=True)
    scheduler._poll_once(reminders=False)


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

    # The model gets day arithmetic wrong ("Monday" became a Saturday), so the
    # tool takes the day by name.
    @pytest.mark.parametrize("day", ["monday", "Friday", "sunday"])
    def test_a_named_day_is_the_next_such_day(self, reminder, scheduler, day):
        result = reminder.execute(message="Rent", at=f"{day} 17:00")
        assert result.success, result.content
        local = next_run(scheduler).astimezone(ZoneInfo(PARIS))
        assert f"{local:%A %H:%M}" == f"{day.title()} 17:00"
        assert local > datetime.now(ZoneInfo(PARIS))
        assert local - datetime.now(ZoneInfo(PARIS)) <= timedelta(days=7, hours=1)

    @pytest.mark.parametrize(
        ("at", "expected"),
        [
            ("next wednesday 10:00", "Wednesday 10:00"),
            ("Wednesday at 10", "Wednesday 10:00"),
            ("dimanche 11h30", "Sunday 11:30"),
            ("vendredi à 18h", "Friday 18:00"),
            ("monday 5pm", "Monday 17:00"),
            ("monday 12:15 am", "Monday 00:15"),
            ("monday 12pm", "Monday 12:00"),
        ],
    )
    def test_other_ways_to_say_it(self, reminder, scheduler, at, expected):
        result = reminder.execute(message="x", at=at)
        assert result.success, result.content
        local = next_run(scheduler).astimezone(ZoneInfo(PARIS))
        assert f"{local:%A %H:%M}" == expected

    @pytest.mark.parametrize("at", ["tonight 8", "tonight 20:00", "ce soir 20h"])
    def test_tonight_is_the_evening(self, at):
        clock = reminder_tool._CLOCK.fullmatch(at)
        assert reminder_tool._clock_time(clock) == (20, 0)

    @pytest.mark.parametrize(
        ("params", "expected"),
        [
            ({"at": "2099-06-15T10:00", "minutes_before": 15}, "07:45"),
            ({"at": "2099-06-15T10:00", "minutes_before": "60"}, "07:00"),
            ({"at": "2099-06-15T10:00", "minutes_before": 0}, "08:00"),
        ],
    )
    def test_ahead_of_an_event(self, reminder, scheduler, params, expected):
        assert reminder.execute(message="Meeting", **params).success
        assert next_run(scheduler).strftime("%H:%M") == expected

    @pytest.mark.parametrize("said", ["Remind me Wednesday at 10", "on Monday at 9"])
    def test_a_lone_day_is_set_once(self, reminder, scheduler, said):
        with user_text_for_tools(said):
            result = reminder.execute(
                message="Water", at="monday 9:00", repeat="weekly"
            )
        (task,) = scheduler.list_tasks()
        assert task.schedule_type == "once"
        assert result.success and "one time only" in result.content

    @pytest.mark.parametrize(
        "said",
        [
            "every day at 8",
            "everyday at 8",
            "daily at 8",
            "Mondays at 8",
            "once a day at 8",
            "Monday to Friday at 8",
            "on weekends at 8",
            "nightly",
            "tous les jours à 8h",
            "tous  les\njours à 8h",
            "tout les jours à 8h",
            "une fois par jour",
            "du lundi au vendredi à 8h",
        ],
    )
    def test_words_that_ask_for_repeating(self, reminder, scheduler, said):
        with user_text_for_tools(said):
            reminder.execute(message="Pills", at="8", repeat="daily")
        (task,) = scheduler.list_tasks()
        assert task.schedule_value == "0 8 * * *"

    def test_the_repeat_may_come_from_an_earlier_message(self, reminder, scheduler):
        talk = Conversation()
        talk.add(Message(role=Role.USER, content="Remind me every Monday to run"))
        talk.add(Message(role=Role.ASSISTANT, content="At what time?"))
        with user_text_for_tools("At 10", AgentContext(conversation=talk)):
            assert reminder.execute(message="Run", at="monday 10:00", repeat="weekly")
        assert len(scheduler.list_tasks()) == 1

    def test_a_made_up_delay_is_refused(self, reminder, scheduler):
        with user_text_for_tools("Remind me to buy milk"):
            result = reminder.execute(message="Buy milk", in_minutes=10)
        assert "Ask them" in result.content
        assert scheduler.list_tasks() == []

    @pytest.mark.parametrize(
        "said",
        [
            "in 5 min",
            "in half an hour",
            "in sixty seconds",
            "a bit later",
            "at noon",
            "tonight",
            "dans une heure",
            "dans quelques instants",
            "ce soir",
            "demain",
        ],
    )
    def test_a_delay_the_user_gave_is_accepted(self, reminder, scheduler, said):
        with user_text_for_tools(f"Remind me {said} to buy milk"):
            assert reminder.execute(message="Buy milk", in_minutes=30).success

    def test_repeating_ahead_of_an_event(self, reminder, scheduler):
        reminder.execute(
            message="Class",
            at="2099-06-16T00:10",
            minutes_before=20,
            repeat="weekly",
        )
        (task,) = scheduler.list_tasks()
        assert task.schedule_value == "50 23 * * 1"

    @pytest.mark.parametrize(
        "params",
        [
            {"in_minutes": 5, "minutes_before": 5},
            {"at": "2099-06-16T10:00", "minutes_before": -5},
            {"at": "2099-06-16T10:00", "minutes_before": 2_000_000_000},
            {
                "at": "2099-06-16T00:10",
                "minutes_before": 20,
                "repeat": "weekdays",
                "repeat_words": "every",
            },
        ],
    )
    def test_bad_lead_times_store_nothing(self, reminder, scheduler, params):
        assert not reminder.execute(message="Meeting", **params).success
        assert scheduler.list_tasks() == []

    def test_tomorrow(self, reminder, scheduler):
        reminder.execute(message="Vet", at="tomorrow 09:00")
        local = next_run(scheduler).astimezone(ZoneInfo(PARIS))
        tomorrow = datetime.now(ZoneInfo(PARIS)).date() + timedelta(days=1)
        assert (local.date(), local.hour) == (tomorrow, 9)

    def test_the_list_shows_local_times(self, reminder, scheduler):
        lister = ListScheduledTasksTool()
        bind_scheduler_tools([lister], scheduler, timezone_name=PARIS)
        reminder.execute(message="Rent", at="2099-06-15T17:00")
        (listed,) = json.loads(lister.execute().content)
        assert listed["next_run"] == "Monday 2099-06-15 17:00"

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

    @pytest.mark.parametrize("repeat", ["daily", "weekly"])
    def test_repeating_starts_on_the_given_day(self, reminder, scheduler, repeat):
        reminder.execute(message="Pills", at="2099-06-15T08:30", repeat=repeat)
        assert next_run(scheduler).isoformat() == "2099-06-15T06:30:00+00:00"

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
            {"message": "x", "at": "monday"},
            {"message": "x", "at": "today 00:00"},
            {"message": "x", "at": "25:00"},
            {"message": "x", "at": "8"},
            {"message": "x", "at": "monday 5:"},
            {"message": "x", "at": "monday 17pm"},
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
        poll(scheduler)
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
        poll(scheduler)
        poll(scheduler)
        assert system.ask.call_count == 1
        assert store.get_task(task.id)["status"] == "completed"
        assert [r["result"] for r in scheduler.runs_after(0)] == ["Sunny"]

    def test_an_error_result_is_recorded_as_a_failure(self, store):
        system = MagicMock()
        system.ask.return_value = {"content": "Unknown agent: x", "error": True}
        scheduler = TaskScheduler(store, system, poll_interval=1)
        scheduler.create_task("Weather?", "once", PAST)
        poll(scheduler)
        (run,) = scheduler.runs_after(0)
        assert run["success"] is False
        assert "Unknown agent" in run["error"]

    def test_a_running_prompt_does_not_hold_up_reminders(self, store):
        started, release = threading.Event(), threading.Event()
        system = MagicMock()
        system.ask.side_effect = lambda *a, **k: started.set() or release.wait(5)
        scheduler = TaskScheduler(store, system, poll_interval=0.02)
        scheduler.create_task("slow", "once", PAST)
        scheduler.start()
        try:
            assert started.wait(5)
            scheduler.create_task("Call", "once", PAST, metadata={"reminder": True})
            assert wait_until(lambda: scheduler.runs_after(0))
            assert scheduler.runs_after(0)[0]["result"] == "Call"
        finally:
            release.set()
            scheduler.stop()

    @pytest.mark.parametrize("change", ["cancel_task", "pause_task"])
    def test_a_queued_task_can_still_be_stopped(self, store, change):
        system = MagicMock()
        scheduler = TaskScheduler(store, system)
        tasks = [scheduler.create_task(n, "once", PAST) for n in ("a", "b")]
        system.ask.side_effect = lambda *a, **k: (
            getattr(scheduler, change)(tasks[1].id) or "ok"
        )
        poll(scheduler)
        assert [call.args[0] for call in system.ask.call_args_list] == ["a"]

    def test_a_reminder_is_not_lost_if_it_cannot_be_logged(self, store, monkeypatch):
        scheduler = TaskScheduler(store)
        scheduler.create_task("Call", "once", PAST, metadata={"reminder": True})
        monkeypatch.setattr(store_module, "_INSERT_LOG", "INSERT INTO missing VALUES")
        poll(scheduler)
        assert scheduler.runs_after(0) == []
        monkeypatch.undo()
        poll(scheduler)
        assert [run["result"] for run in scheduler.runs_after(0)] == ["Call"]

    def test_two_processes_do_not_run_a_task_twice(self, tmp_path):
        both = [TaskScheduler(SchedulerStore(tmp_path / "s.db")) for _ in range(2)]
        task = both[0].create_task("x", "once", PAST, metadata={"reminder": True})
        assert [scheduler._claim(task) for scheduler in both] == [True, False]
        for scheduler in both:
            scheduler.close()

    def test_an_interrupted_prompt_is_not_repeated(self, store):
        scheduler = TaskScheduler(store, MagicMock())
        assert scheduler._claim(scheduler.create_task("x", "once", PAST))
        restarted = TaskScheduler(store, MagicMock())
        poll(restarted)
        restarted._system.ask.assert_not_called()

    def test_without_a_system_prompts_wait(self, store):
        scheduler = TaskScheduler(store)
        task = scheduler.create_task("x", "once", PAST)
        poll(scheduler)
        assert store.get_task(task.id)["status"] == "active"

    def test_one_broken_task_does_not_stop_the_others(self, store):
        scheduler = TaskScheduler(store)
        broken = scheduler.create_task("bad", "cron", "0 8 * * *")
        store.update_task(
            {
                **broken.to_dict(),
                "schedule_value": "nonsense",
                "next_run": PAST,
                "metadata": {"reminder": True},
            }
        )
        scheduler.create_task("good", "once", PAST, metadata={"reminder": True})
        poll(scheduler)
        assert [run["result"] for run in scheduler.runs_after(0)] == ["good"]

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
        poll(scheduler)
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

    def test_tasks_saved_by_older_versions_are_converted(self, scheduler, store):
        task = scheduler.create_task("x", "once", "2099-01-15T17:40:00+01:00")
        store.update_task({**task.to_dict(), "next_run": "2099-01-15T17:40:00+01:00"})
        scheduler.start()
        scheduler.stop()
        assert store.get_task(task.id)["next_run"] == "2099-01-15T16:40:00+00:00"

    def test_a_time_in_the_repeated_autumn_hour_fires_once(self):
        # Paris clocks go from 03:00 back to 02:00 on 2026-10-25 at 01:00 UTC.
        now = datetime(2026, 10, 24, 12, tzinfo=timezone.utc)
        runs = []
        for _ in range(2):
            now = datetime.fromisoformat(
                TaskScheduler._compute_next_cron("30 2 * * *", now, PARIS)
            )
            runs.append(now.isoformat())
        assert runs == ["2026-10-25T00:30:00+00:00", "2026-10-26T01:30:00+00:00"]

    @pytest.mark.parametrize("zone", [PARIS, "local"])
    def test_the_next_run_is_never_in_the_past(self, zone):
        now = datetime(2026, 10, 25, 1, 5, tzinfo=timezone.utc)
        run = TaskScheduler._compute_next_cron("*/30 * * * *", now, zone)
        assert datetime.fromisoformat(run) > now

    @pytest.mark.parametrize(
        ("at", "expected"),
        [
            ("17:00", "2099-06-15T15:00:00+00:00"),
            ("09:00", "2099-06-16T07:00:00+00:00"),
            ("monday 17:00", "2099-06-15T15:00:00+00:00"),
            ("monday 09:00", "2099-06-22T07:00:00+00:00"),
            ("tuesday 09:00", "2099-06-16T07:00:00+00:00"),
            ("next monday 17:00", "2099-06-22T15:00:00+00:00"),
            ("tonight 8", "2099-06-15T18:00:00+00:00"),
            ("tonight 12:00", "2099-06-15T22:00:00+00:00"),
            ("tonight 1:30", "2099-06-15T23:30:00+00:00"),
        ],
    )
    def test_a_clock_time_is_today_unless_past(self, monkeypatch, at, expected):
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):  # Monday, 14:00 in Paris
                return cls(2099, 6, 15, 12, tzinfo=timezone.utc).astimezone(tz)

        monkeypatch.setattr(reminder_tool, "datetime", Frozen)
        moment = reminder_tool._parse_at(at, PARIS)
        assert moment.astimezone(timezone.utc).isoformat() == expected

    def test_without_a_named_zone_the_machine_clock_is_used(self, scheduler):
        tool = SetReminderTool()
        bind_scheduler_tools([tool], scheduler)
        assert tool.execute(message="x", at="2099-06-15T17:00").success
        assert next_run(scheduler) == datetime(2099, 6, 15, 17).astimezone(timezone.utc)

    def test_the_browser_zone_reaches_the_tool(self, scheduler):
        # Tools run on worker threads, which do not inherit the request context.
        tool = SetReminderTool()
        bind_scheduler_tools([tool], scheduler, timezone_name=PARIS)
        token = set_request_timezone("America/New_York")
        try:
            arguments = json.dumps({"message": "x", "at": "2099-06-15T17:00"})
            call = ToolCall(id="1", name="set_reminder", arguments=arguments)
            assert ToolExecutor([tool]).execute(call).success
        finally:
            reset_request_timezone(token)
        assert next_run(scheduler).isoformat() == "2099-06-15T21:00:00+00:00"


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

    def test_a_past_time_is_refused(self, tool, scheduler):
        result = tool.execute(
            prompt="News", schedule_type="once", schedule_value="2020-01-01T07:30"
        )
        assert result.success is False
        assert "past" in result.content
        assert scheduler.list_tasks() == []

    def test_the_reply_gives_the_local_time(self, tool):
        result = tool.execute(
            prompt="News", schedule_type="once", schedule_value="2099-06-15T17:00"
        )
        assert json.loads(result.content)["next_run"] == "Monday 2099-06-15 17:00"

    def test_tools_may_be_given_as_a_list(self, tool, scheduler):
        assert self.run(tool, tools=["web_search"]).success
        assert self.run(tool, tools=["shell_exec"]).success is False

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
        poll(scheduler)
        runs = scheduler.runs_after(0)
        assert [r["result"] for r in runs] == ["a", "b"]
        assert [r["result"] for r in scheduler.runs_after(runs[0]["id"])] == ["b"]
        assert scheduler.latest_run_id() == runs[-1]["id"]
