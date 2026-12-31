"""Google access must stay read-only: no write scope, and no write request."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

import openjarvis
from openjarvis.connectors.google_readonly import (
    GoogleReadOnlyError,
    check_google_request,
)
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
    # The registry is emptied between tests, so look at the modules themselves.
    from openjarvis import channels

    assert "gmail" not in channels._CHANNEL_MODULES
    assert importlib.util.find_spec("openjarvis.channels.gmail") is None


@pytest.mark.parametrize("host", ["smtp.gmail.com", "SMTP-relay.gmail.com."])
def test_the_email_channel_does_not_send_through_google(host, monkeypatch):
    from openjarvis.channels import email_channel

    smtp = MagicMock()
    monkeypatch.setattr(email_channel.smtplib, "SMTP", smtp)
    channel = email_channel.EmailChannel(smtp_host=host, username="me", password="x")
    assert channel.send("someone@example.com", "hi") is False
    smtp.assert_not_called()


def test_the_email_channel_does_not_mark_gmail_as_read():
    from openjarvis.channels.email_channel import EmailChannel

    channel = EmailChannel(
        smtp_host="smtp.example.com", imap_host="imap.gmail.com", username="me"
    )
    channel.connect()
    assert channel._listener_thread is None


@pytest.mark.parametrize("method", ["POST", "PATCH", "PUT", "DELETE"])
def test_the_http_tool_cannot_write_to_google(method, no_network, monkeypatch):
    from openjarvis.tools import http_request

    monkeypatch.setattr(http_request, "check_ssrf", lambda url: None)
    result = http_request.HttpRequestTool().execute(
        url="https://www.googleapis.com/calendar/v3/calendars/primary/events",
        method=method,
    )
    assert result.success is False
    assert "read-only" in result.content
    assert no_network == []


@pytest.mark.parametrize(
    "url",
    [
        "https://www.googleapis\u3002com/calendar/v3/calendars/primary/events",
        "https://WWW.GoogleAPIs.com./calendar/v3/x",
        "https://apidata.googleusercontent.com/caldav/v2/me/events/x",
        "https://www.google.com/calendar/dav/me/events/x",
    ],
)
def test_other_spellings_of_a_google_host_are_refused(url):
    with pytest.raises(GoogleReadOnlyError):
        check_google_request("PUT", url)
    check_google_request("GET", url)


def test_other_hosts_can_still_be_written_to():
    check_google_request("POST", "https://notgoogleapis.com/x")


def test_the_native_http_client_is_checked_too(monkeypatch):
    from openjarvis import _rust_bridge
    from openjarvis.tools import http_request

    native = MagicMock()
    monkeypatch.setattr(_rust_bridge, "get_rust_module", lambda: native)
    monkeypatch.setattr(http_request, "check_ssrf", lambda url: None)
    result = http_request.HttpRequestTool().execute(
        url="https://www.googleapis.com/calendar/v3/x?access_token=t", method="DELETE"
    )
    assert result.success is False
    native.HttpRequestTool.assert_not_called()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path syntax")
def test_windows_path_aliases_do_not_expose_tokens(tmp_path, monkeypatch):
    from openjarvis.security.file_policy import is_sensitive_file

    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    token = tmp_path / "connectors" / "google.json"
    token.parent.mkdir()
    token.write_text("{}")
    assert is_sensitive_file(f"\\\\?\\{token}")


def test_file_tools_cannot_read_stored_tokens(tmp_path, monkeypatch):
    from openjarvis.security.file_policy import is_sensitive_file

    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    assert is_sensitive_file(tmp_path / "connectors" / "google.json")
    assert is_sensitive_file(tmp_path / "x" / ".." / "connectors" / "google.json")
    assert not is_sensitive_file(tmp_path / "notes.txt")
