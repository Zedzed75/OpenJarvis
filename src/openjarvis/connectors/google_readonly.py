"""Google access is read-only in this fork.

The assistant may read mail, calendars, files, contacts and tasks. It must never
create, change, send or delete anything, whatever scopes a stored token carries.
"""

from __future__ import annotations

from typing import NoReturn


class GoogleReadOnlyError(PermissionError):
    """Raised instead of sending a request that would change Google data."""


def refuse_google_write(action: str) -> NoReturn:
    """Refuse *action*, a short description such as ``"archive an email"``."""
    raise GoogleReadOnlyError(f"Refused to {action}: Google access is read-only")


__all__ = ["GoogleReadOnlyError", "refuse_google_write"]
