"""Synthetic hook payloads (same shape as tests/fixtures/hooks) and a fake evaluator."""

from __future__ import annotations

import copy
from typing import Any

from aftercode.evaluator import EvalRequest, EvalResult

CWD = "/Users/USER/projects/demo-app"


def prompt(session: str, pid: str, text: str, cwd: str = CWD) -> dict[str, Any]:
    return {"session_id": session, "prompt_id": pid, "cwd": cwd, "hook_event_name": "UserPromptSubmit",
            "prompt": text}


def notification(session: str, pid: str, task_id: str, cwd: str = CWD) -> dict[str, Any]:
    text = (f"<task-notification>\n<task-id>{task_id}</task-id>\n<status>completed</status>\n"
            f"<result>done</result>\n</task-notification>")
    return prompt(session, pid, text, cwd)


def edit(session: str, pid: str, file: str = "calc.py", old: str = "a", new: str = "b",
         agent_id: str | None = None, cwd: str = CWD) -> dict[str, Any]:
    d: dict[str, Any] = {
        "session_id": session, "prompt_id": pid, "cwd": cwd, "hook_event_name": "PostToolUse",
        "tool_name": "Edit",
        "tool_input": {"file_path": f"{cwd}/{file}", "old_string": old, "new_string": new, "replace_all": False},
    }
    if agent_id:
        d["agent_id"] = agent_id
        d["agent_type"] = "general-purpose"
    return d


def write(session: str, pid: str, file: str = "calc.py", content: str = "x = 1\n", cwd: str = CWD) -> dict[str, Any]:
    return {"session_id": session, "prompt_id": pid, "cwd": cwd, "hook_event_name": "PostToolUse",
            "tool_name": "Write", "tool_input": {"file_path": f"{cwd}/{file}", "content": content}}


def stop(session: str, pid: str, message: str = "done", running: tuple[str, ...] = (), cwd: str = CWD) -> dict[str, Any]:
    return {
        "session_id": session, "prompt_id": pid, "cwd": cwd, "hook_event_name": "Stop",
        "stop_hook_active": False, "last_assistant_message": message,
        "background_tasks": [
            {"id": t, "type": "subagent", "status": "running", "description": "task", "agent_type": "general-purpose"}
            for t in running
        ],
        "session_crons": [],
    }


LONG_PROMPT = "Add input validation to the signup handler so empty emails return a 400 with a clear message."

REVIEW_IMPROVE = {"verdict": "improve", "issue_tag": "no-acceptance-criteria", "issue": "No way to check the result.",
                  "rewrite": "Add input validation … Done when <test> passes."}
REVIEW_OK = {"verdict": "ok", "issue_tag": "", "issue": "", "rewrite": ""}


def lesson_output(domain: str = "python", topic: str = "docstrings", **extra: Any) -> dict[str, Any]:
    out = {
        "skip": False, "skip_reason": "", "domain": domain, "topic": topic,
        "key_point": "Docstrings document intent where tools can read it.",
        "why_here": "The new function had no description.",
        "snippet": {"file": "calc.py", "code": 'def add(a, b):\n    """Return the sum."""'},
        "pitfalls": ["A docstring that repeats the name adds nothing."],
    }
    out.update(extra)
    return out


class FakeEvaluator:
    """Answers by job kind; records every request. Never starts a process."""

    def __init__(self, review: dict[str, Any] | None = None, lesson: dict[str, Any] | None = None,
                 fail: bool = False) -> None:
        self.review = review or REVIEW_IMPROVE
        self.lesson = lesson or lesson_output()
        self.fail = fail
        self.requests: list[EvalRequest] = []

    def evaluate(self, request: EvalRequest) -> EvalResult:
        self.requests.append(request)
        if self.fail:
            return EvalResult(ok=False, output=None, cost_usd=0.001, duration_ms=5, error="exit code 1: boom")
        out = self.review if request.kind == "prompt_review" else self.lesson
        return EvalResult(ok=True, output=copy.deepcopy(out), cost_usd=0.001, duration_ms=5)

    def kinds(self) -> list[str]:
        return [r.kind for r in self.requests]
