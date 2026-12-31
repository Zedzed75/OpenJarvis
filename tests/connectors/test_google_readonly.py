"""Google access must stay read-only: no write scope, and no write request."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

import openjarvis
from openjarvis.connectors.google_readonly import GoogleReadOnlyError
from openjarvis.connectors.oauth import GOOGLE_ALL_SCOPES

SRC = Path(openjarvis.__file__).parent
IDENTITY_SCOPES = {"openid", "email", "profile"}


@pytest.fixture()
def no_network(monkeypatch):
    """Record any HTTP request instead of sending it."""
    calls = []

    def record(method):
        return lambda *a, **k: calls.append((method, a)) or MagicMock()

    for method in ("get", "post", "put", "patch", "delete", "request"):
        monkeypatch.setattr(httpx, method, record(method))
    return calls


def test_every_requested_scope_is_read_only():
    assert [
        s
        for s in GOOGLE_ALL_SCOPES
        if s not in IDENTITY_SCOPES and not s.endswith(".readonly")
    ] == []


def test_reading_mail_and_calendar_is_still_requested():
    joined = " ".join(GOOGLE_ALL_SCOPES)
    assert "auth/gmail.readonly" in joined
    assert "auth/calendar.readonly" in joined


@pytest.mark.parametrize("package", ["connectors", "channels", "tools", "server"])
def test_no_module_names_a_google_write_scope(package):
    scope = re.compile(r"googleapis\.com/auth/[\w.]+")
    found = {
        f"{path.name}: {match}"
        for path in (SRC / package).rglob("*.py")
        for match in scope.findall(path.read_text(encoding="utf-8"))
        if not match.endswith(".readonly")
    }
    assert found == set()


@pytest.mark.parametrize("method", ["accept_event", "decline_event"])
def test_calendar_writes_are_refused_without_a_request(method, no_network):
    from openjarvis.connectors.gcalendar import GCalendarConnector

    with pytest.raises(GoogleReadOnlyError, match="read-only"):
        getattr(GCalendarConnector(), method)("evt1")
    assert no_network == []


@pytest.mark.parametrize("method", ["delete_message", "archive_message"])
def test_gmail_writes_are_refused_without_a_request(method, no_network):
    from openjarvis.connectors.gmail import GmailConnector

    with pytest.raises(GoogleReadOnlyError, match="read-only"):
        getattr(GmailConnector(), method)("msg1")
    assert no_network == []


@pytest.mark.parametrize(
    ("executor", "payload"),
    [
        ("_exec_email_delete", {"message_id": "m1"}),
        ("_exec_email_archive", {"message_id": "m1"}),
        ("_exec_calendar_accept", {"event_id": "e1"}),
        ("_exec_calendar_decline", {"event_id": "e1"}),
    ],
)
def test_an_approved_action_reports_the_refusal(executor, payload, no_network):
    from openjarvis.tools import proactive_tools

    success, message = getattr(proactive_tools, executor)(payload)
    assert success is False
    assert "read-only" in message
    assert no_network == []


def test_there_is_no_gmail_sending_channel():
    import openjarvis.channels  # noqa: F401
    from openjarvis.core.registry import ChannelRegistry

    assert not ChannelRegistry.contains("gmail")
