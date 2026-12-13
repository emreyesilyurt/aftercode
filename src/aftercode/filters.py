"""Prompt review skip rules, edit filters and lesson card limits."""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, replace
from typing import Any

from .config import CaptureConfig, LessonConfig, PromptReviewConfig
from .events import NOTIFICATION_PREFIX, Edit

ELLIPSIS = "…"


# -- prompt review skip rules (pause and daily cap live in the engine) --------

def prompt_skip_reason(prompt: str, cfg: PromptReviewConfig) -> str | None:
    text = prompt.strip()
    if text.startswith("/"):
        return "slash command"
    if text.startswith(NOTIFICATION_PREFIX):
        return "not written by the user"
    if len(text) < cfg.min_chars:
        return f"shorter than {cfg.min_chars} chars"
    return None


# -- edit filters ---------------------------------------------------------

def _relative(file: str, cwd: str) -> str:
    if cwd:
        try:
            rel = os.path.relpath(file, cwd)
            if not rel.startswith(".." + os.sep) and rel != "..":
                return rel
        except ValueError:
            pass
    return file.lstrip("/")


def is_excluded(file: str, cwd: str, globs: list[str]) -> bool:
    rel = _relative(file, cwd).replace(os.sep, "/")
    parts = rel.split("/")
    for pattern in globs:
        if "/" in pattern:
            # match the pattern against every suffix of the path: "node_modules/**"
            # catches both "node_modules/x.js" and "web/node_modules/x.js"
            if any(fnmatch.fnmatchcase("/".join(parts[i:]), pattern) for i in range(len(parts))):
                return True
        elif fnmatch.fnmatchcase(parts[-1], pattern):
            return True
    return False


def _cut(text: str, budget: int) -> tuple[str, int]:
    if len(text) <= budget:
        return text, budget - len(text)
    return text[:budget], 0


def filter_edits(edits: tuple[Edit, ...] | list[Edit], cwd: str, cfg: CaptureConfig) -> list[Edit]:
    """Drop excluded files, then cut each file to max_chars_per_file and all to max_chars_total."""
    out: list[Edit] = []
    used: dict[str, int] = {}
    total_left = cfg.max_chars_total
    for e in edits:
        if is_excluded(e.file, cwd, cfg.exclude_globs):
            continue
        budget = min(cfg.max_chars_per_file - used.get(e.file, 0), total_left)
        if budget <= 0:
            continue
        start = budget
        if e.tool == "Write":
            content, budget = _cut(e.content, budget)
            cut = replace(e, content=content)
        else:
            old, budget = _cut(e.old, budget)
            new, budget = _cut(e.new, budget)
            cut = replace(e, old=old, new=new)
        spent = start - budget
        used[e.file] = used.get(e.file, 0) + spent
        total_left -= spent
        out.append(cut)
    return out


# -- card limits ----------------------------------------------------------

def _truncate_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) <= max_words:
        return text
    return " ".join(words[:max_words]) + ELLIPSIS if max_words > 0 else ELLIPSIS


def count_words(lesson: dict[str, Any]) -> int:
    texts = [lesson.get("key_point", ""), lesson.get("why_here", ""), *lesson.get("pitfalls", [])]
    return sum(len(str(t).split()) for t in texts)


_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")


def split_sentences(text: str) -> list[str]:
    """Split prose after `.`, `!`, `?` or `…` followed by whitespace."""
    return [part for part in _SENTENCE_END.split(text.strip()) if part]


@dataclass(frozen=True)
class WordCut:
    """What the word limit removed from one lesson (logged by the engine)."""

    words_before: int
    words_after: int
    max_words: int
    dropped_pitfalls: int
    dropped_sentences: int

    @property
    def still_over(self) -> bool:
        return self.words_after > self.max_words


def fit_words(lesson: dict[str, Any], max_words: int) -> tuple[dict[str, Any], WordCut | None]:
    """Bring prose within ``max_words`` without cutting inside a sentence.

    First drop pitfalls from the end, then whole sentences from the end of
    ``why_here`` and ``key_point``. The first sentence always stays, even if it
    alone is over the limit. Returns the lesson and what was cut (None: under the limit).
    """
    out = dict(lesson)
    before = count_words(out)
    if before <= max_words:
        return out, None
    pitfalls = list(out.get("pitfalls") or [])
    dropped_pitfalls = 0
    while pitfalls and count_words({**out, "pitfalls": pitfalls}) > max_words:
        pitfalls.pop()
        dropped_pitfalls += 1
    out["pitfalls"] = pitfalls
    dropped_sentences = 0
    if count_words(out) > max_words:
        parts = [(key, sentence) for key in ("key_point", "why_here")
                 for sentence in split_sentences(str(out.get(key, "")))]
        # Every pitfall is gone by now; only key_point and why_here are left to cut.
        while len(parts) > 1 and sum(len(sent.split()) for _, sent in parts) > max_words:
            parts.pop()
            dropped_sentences += 1
        for key in ("key_point", "why_here"):
            out[key] = " ".join(sent for k, sent in parts if k == key)
    return out, WordCut(before, count_words(out), max_words, dropped_pitfalls, dropped_sentences)


def limit_lesson(lesson: dict[str, Any], cfg: LessonConfig) -> tuple[dict[str, Any], WordCut | None]:
    """Apply the lesson limits: snippet lines (cut with …), pitfall count, word count."""
    out = dict(lesson)
    snippet = dict(out.get("snippet") or {})
    lines = str(snippet.get("code", "")).splitlines()
    if len(lines) > cfg.snippet_max_lines:
        lines = lines[: cfg.snippet_max_lines] + [ELLIPSIS]
    snippet["code"] = "\n".join(lines)
    out["snippet"] = snippet
    out["pitfalls"] = [str(p) for p in (out.get("pitfalls") or [])][: cfg.max_pitfalls]
    return fit_words(out, cfg.max_words)


def enforce_lesson_limits(lesson: dict[str, Any], cfg: LessonConfig) -> dict[str, Any]:
    return limit_lesson(lesson, cfg)[0]


def enforce_rewrite_limit(review: dict[str, Any], cfg: PromptReviewConfig) -> dict[str, Any]:
    out = dict(review)
    out["rewrite"] = _truncate_words(str(out.get("rewrite", "")), cfg.rewrite_max_words)
    return out
