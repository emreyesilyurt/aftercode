"""Merge and remove aftercode hook entries in Claude Code settings.

Pure functions on parsed settings dicts; file handling lives in ``install.py``.
Only handlers whose command points at the aftercode emitter are ever touched.
"""

from __future__ import annotations

import copy
import shlex
from typing import Any

from .paths import EMIT_MARKER

# (event, matcher) pairs aftercode registers. ``None`` means the group has no matcher.
HOOK_EVENTS: tuple[tuple[str, str | None], ...] = (
    ("UserPromptSubmit", None),
    ("PostToolUse", "Edit|Write"),
    ("Stop", None),
)


class SettingsError(ValueError):
    """settings.json has a shape aftercode refuses to edit."""


def emit_command(emit_path: str) -> str:
    return shlex.quote(emit_path)


def desired_handler(emit_path: str) -> dict[str, Any]:
    return {"type": "command", "command": emit_command(emit_path), "async": True}


def desired_group(matcher: str | None, emit_path: str) -> dict[str, Any]:
    group: dict[str, Any] = {}
    if matcher is not None:
        group["matcher"] = matcher
    group["hooks"] = [desired_handler(emit_path)]
    return group


def is_aftercode_handler(handler: Any) -> bool:
    return (
        isinstance(handler, dict)
        and handler.get("type") == "command"
        and EMIT_MARKER in str(handler.get("command", ""))
    )


def _hooks_table(settings: dict[str, Any], create: bool) -> dict[str, Any] | None:
    if not isinstance(settings, dict):
        raise SettingsError("settings.json must contain a JSON object")
    hooks = settings.get("hooks")
    if hooks is None:
        if not create:
            return None
        hooks = settings["hooks"] = {}
    if not isinstance(hooks, dict):
        raise SettingsError('"hooks" in settings.json must be an object')
    return hooks


def _groups(hooks: dict[str, Any], event: str) -> list[Any]:
    groups = hooks.get(event)
    if groups is None:
        return []
    if not isinstance(groups, list):
        raise SettingsError(f'"hooks.{event}" in settings.json must be an array')
    return groups


def _strip_aftercode(groups: list[Any]) -> tuple[list[Any], bool]:
    """Remove aftercode handlers; drop groups that only held aftercode handlers."""
    out: list[Any] = []
    changed = False
    for group in groups:
        handlers = group.get("hooks") if isinstance(group, dict) else None
        if not isinstance(handlers, list):
            out.append(group)
            continue
        kept = [h for h in handlers if not is_aftercode_handler(h)]
        if len(kept) == len(handlers):
            out.append(group)
            continue
        changed = True
        if kept:
            new_group = dict(group)
            new_group["hooks"] = kept
            out.append(new_group)
    return out, changed


def is_installed(settings: dict[str, Any], emit_path: str) -> bool:
    hooks = _hooks_table(settings, create=False)
    if hooks is None:
        return False
    return all(
        desired_group(matcher, emit_path) in _groups(hooks, event)
        for event, matcher in HOOK_EVENTS
    )


def merge(settings: dict[str, Any], emit_path: str) -> dict[str, Any]:
    """Return a copy of ``settings`` with exactly one aftercode group per event."""
    result = copy.deepcopy(settings)
    hooks = _hooks_table(result, create=True)
    assert hooks is not None
    for event, matcher in HOOK_EVENTS:
        groups = _groups(hooks, event)
        wanted = desired_group(matcher, emit_path)
        ours = [
            g for g in groups
            if isinstance(g, dict) and any(is_aftercode_handler(h) for h in g.get("hooks") or [])
        ]
        if ours == [wanted]:
            continue  # already exactly right: leave position and order untouched
        stripped, _ = _strip_aftercode(groups)
        hooks[event] = stripped + [wanted]
    return result


def remove(settings: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``settings`` without any aftercode handler."""
    result = copy.deepcopy(settings)
    hooks = _hooks_table(result, create=False)
    if hooks is None:
        return result
    removed_any = False
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        stripped, changed = _strip_aftercode(groups)
        if not changed:
            continue
        removed_any = True
        if stripped:
            hooks[event] = stripped
        else:
            del hooks[event]
    if removed_any and not hooks:
        del result["hooks"]
    return result
