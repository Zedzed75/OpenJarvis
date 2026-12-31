"""Google access is read-only in this fork.

The assistant may read mail, calendars, files, contacts and tasks. It must never
create, change, send or delete anything, whatever scopes a stored token carries.
"""

from __future__ import annotations

from typing import NoReturn

import httpx

_MAIL_DOMAINS = ("gmail.com", "googlemail.com", "google.com")
_API_DOMAINS = ("googleapis.com", "googleusercontent.com", "google.com")


class GoogleReadOnlyError(PermissionError):
    """Raised instead of sending a request that would change Google data."""


def refuse_google_write(action: str) -> NoReturn:
    """Refuse *action*, a short description such as ``"archive an email"``."""
    raise GoogleReadOnlyError(f"Refused to {action}: Google access is read-only")


def _within(host: str, *domains: str) -> bool:
    host = host.strip().lower().rstrip(".")
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def is_google_mail_host(host: str) -> bool:
    """Return whether *host* is a Google SMTP or IMAP server."""
    return _within(host, *_MAIL_DOMAINS)


def check_google_request(method: str, url: str) -> None:
    """Refuse a request to a Google API that is not a plain read."""
    # The host as httpx will contact it: look-alike dots are already normalised.
    host = httpx.URL(url).raw_host.decode("ascii")
    if method.upper() not in ("GET", "HEAD", "OPTIONS") and _within(
        host, *_API_DOMAINS
    ):
        refuse_google_write(f"send {method.upper()} to {host}")


__all__ = [
    "GoogleReadOnlyError",
    "check_google_request",
    "is_google_mail_host",
    "refuse_google_write",
]
