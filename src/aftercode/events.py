"""Typed view of the hook payloads aftercode consumes."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

NOTIFICATION_PREFIX = "<task-notification>"  # observed with claude 2.1.346; not a documented format
_TASK_ID = re.compile(r"<task-id>\s*([^<\s]+)\s*</task-id>")

EDIT_TOOLS = ("Edit", "Write")


@dataclass(frozen=True)
class PromptEvent:
    session_id: str
    prompt_id: str
    cwd: str
    prompt: str

    @property
    def is_notification(self) -> bool:
        return self.prompt.lstrip().startswith(NOTIFICATION_PREFIX)

    @property
    def notification_task_id(self) -> str | None:
        m = _TASK_ID.search(self.prompt)
        return m.group(1) if m else None


@dataclass(frozen=True)
class Edit:
    tool: str  # "Edit" | "Write"
    file: str
    old: str = ""
    new: str = ""
    content: str = ""

    def as_job_input(self) -> dict[str, str]:
        if self.tool == "Write":
            return {"tool": "Write", "file": self.file, "content": self.content}
        return {"tool": "Edit", "file": self.file, "old": self.old, "new": self.new}


@dataclass(frozen=True)
class EditEvent:
    session_id: str
    prompt_id: str
    cwd: str
    edit: Edit
    agent_id: str | None = None


@dataclass(frozen=True)
class StopEvent:
    session_id: str
    prompt_id: str
    cwd: str
    last_assistant_message: str
    running_task_ids: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class IgnoredEvent:
    reason: str


Event = PromptEvent | EditEvent | StopEvent | IgnoredEvent


def project_name(cwd: str) -> str:
    return os.path.basename(cwd.rstrip("/")) or cwd or "?"


def _str(d: dict[str, Any], key: str) -> str:
    v = d.get(key)
    return v if isinstance(v, str) else ""


def parse_event(payload: Any) -> Event:
    if not isinstance(payload, dict):
        return IgnoredEvent("payload is not an object")
    name = payload.get("hook_event_name")
    session_id, prompt_id = _str(payload, "session_id"), _str(payload, "prompt_id")
    if not session_id or not prompt_id:
        return IgnoredEvent(f"{name}: missing session_id or prompt_id")
    cwd = _str(payload, "cwd")
    if name == "UserPromptSubmit":
        return PromptEvent(session_id, prompt_id, cwd, _str(payload, "prompt"))
    if name == "PostToolUse":
        tool = payload.get("tool_name")
        ti = payload.get("tool_input")
        if tool not in EDIT_TOOLS or not isinstance(ti, dict):
            # NotebookEdit payloads were never captured; their fields are unverified.
            return IgnoredEvent(f"PostToolUse: unsupported tool {tool!r}")
        file = _str(ti, "file_path")
        if not file:
            return IgnoredEvent("PostToolUse: missing file_path")
        if tool == "Write":
            edit = Edit("Write", file, content=_str(ti, "content"))
        else:
            edit = Edit("Edit", file, old=_str(ti, "old_string"), new=_str(ti, "new_string"))
        agent = payload.get("agent_id")
        return EditEvent(session_id, prompt_id, cwd, edit, agent if isinstance(agent, str) and agent else None)
    if name == "Stop":
        tasks = payload.get("background_tasks")
        running: set[str] = set()
        if isinstance(tasks, list):
            for t in tasks:
                if (
                    isinstance(t, dict)
                    and t.get("type") == "subagent"
                    and t.get("status") == "running"
                    and isinstance(t.get("id"), str)
                ):
                    running.add(t["id"])
        return StopEvent(session_id, prompt_id, cwd, _str(payload, "last_assistant_message"), frozenset(running))
    return IgnoredEvent(f"unsupported event {name!r}")
