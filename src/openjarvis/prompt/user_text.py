"""What the user wrote, for tools that must check the model's reading of it.

A small model asked to justify a tool call invents the user's words, so a tool
that needs proof has to read the message itself.
"""

from __future__ import annotations

import contextvars
from contextlib import contextmanager
from typing import Any, Iterator, Optional

# Enough for "Remind me every Monday", "At what time?", "At 10".
_RECENT_MESSAGES = 3

_user_text: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "openjarvis_user_text", default=None
)


@contextmanager
def user_text_for_tools(text: str, context: Any = None) -> Iterator[None]:
    """Let tools called in this block read *text* and the user's last messages."""
    conversation = getattr(context, "conversation", None)
    earlier = [
        str(message.content or "")
        for message in getattr(conversation, "messages", None) or []
        if getattr(message.role, "value", message.role) == "user"
    ]
    token = _user_text.set("\n".join([*earlier, text][-_RECENT_MESSAGES:]))
    try:
        yield
    finally:
        _user_text.reset(token)


def recent_user_text() -> Optional[str]:
    """Return the user's last messages, or ``None`` outside a conversation."""
    return _user_text.get()
