"""JSON Schemas passed to ``--json-schema``."""

from __future__ import annotations

from typing import Any

from .config import LessonConfig

ISSUE_TAGS = (
    "missing-context",
    "vague-goal",
    "no-acceptance-criteria",
    "no-constraints",
    "too-broad",
    "other",
)


def prompt_review_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["verdict", "issue_tag", "issue", "rewrite"],
        "properties": {
            "verdict": {"type": "string", "enum": ["ok", "improve"]},
            "issue_tag": {"type": "string", "enum": ["", *ISSUE_TAGS]},
            "issue": {"type": "string"},
            "rewrite": {"type": "string"},
        },
    }


def lesson_schema(cfg: LessonConfig) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["skip", "skip_reason", "domain", "topic", "key_point", "why_here", "snippet", "pitfalls"],
        "properties": {
            "skip": {"type": "boolean"},
            "skip_reason": {"type": "string"},
            "domain": {"type": "string"},
            "topic": {"type": "string"},
            "key_point": {"type": "string"},
            "why_here": {"type": "string"},
            "snippet": {
                "type": "object",
                "additionalProperties": False,
                "required": ["file", "code"],
                "properties": {"file": {"type": "string"}, "code": {"type": "string"}},
            },
            "pitfalls": {"type": "array", "items": {"type": "string"}, "maxItems": cfg.max_pitfalls},
        },
    }


def valid_prompt_review(out: dict[str, Any]) -> bool:
    """Schema shape, plus: an `improve` verdict must carry a tag, an issue and a rewrite."""
    shape_ok = (
        out.get("verdict") in ("ok", "improve")
        and out.get("issue_tag") in ("", *ISSUE_TAGS)
        and isinstance(out.get("issue"), str)
        and isinstance(out.get("rewrite"), str)
    )
    if not shape_ok:
        return False
    if out["verdict"] == "improve":
        return bool(out["issue_tag"]) and bool(out["issue"].strip()) and bool(out["rewrite"].strip())
    return True


def valid_lesson(out: dict[str, Any]) -> bool:
    if not isinstance(out.get("skip"), bool):
        return False
    if out["skip"]:
        return True
    snippet = out.get("snippet")
    return (
        all(isinstance(out.get(k), str) and out.get(k) for k in ("domain", "topic", "key_point"))
        and isinstance(out.get("why_here"), str)
        and isinstance(snippet, dict)
        and isinstance(snippet.get("code"), str)
        and isinstance(out.get("pitfalls"), list)
    )
