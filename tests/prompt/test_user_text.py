"""The user's own words reach the tools, including on worker threads."""

from openjarvis.agents.orchestrator import OrchestratorAgent
from openjarvis.core.types import ToolResult
from openjarvis.prompt.user_text import recent_user_text
from openjarvis.tools._stubs import BaseTool, ToolSpec


class _Spy(BaseTool):
    tool_id = "spy"

    def __init__(self):
        self.seen = []

    @property
    def spec(self):
        return ToolSpec(name="spy", description="", parameters={"type": "object"})

    def execute(self, **params):
        self.seen.append(recent_user_text())
        return ToolResult(tool_name="spy", content="ok", success=True)


class _Engine:
    engine_id = "fake"

    def __init__(self):
        call = {"name": "spy", "arguments": "{}"}
        self.replies = [
            {"content": "", "tool_calls": [{"id": "1", **call}, {"id": "2", **call}]},
            {"content": "done"},
        ]

    def generate(self, messages, **kwargs):
        return {"usage": {}, "finish_reason": "stop", **self.replies.pop(0)}


def test_tools_see_what_the_user_wrote():
    spy = _Spy()
    OrchestratorAgent(_Engine(), "m", tools=[spy]).run("Remind me Wednesday")
    assert spy.seen == ["Remind me Wednesday"] * len(spy.seen) and spy.seen
    assert recent_user_text() is None
