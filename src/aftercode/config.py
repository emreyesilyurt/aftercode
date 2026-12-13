"""Configuration loader for ``~/.aftercode/config.toml``."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

from . import paths


class ConfigError(ValueError):
    pass


@dataclass
class EvaluatorConfig:
    auth: str = "plan"  # "plan" | "api_key"
    timeout_s: float = 60
    max_parallel: int = 1
    max_calls_per_day: int = 200


@dataclass
class ModelsConfig:
    prompt_review: str = "haiku"
    lesson: str = "sonnet"


@dataclass
class PromptReviewConfig:
    enabled: bool = True  # false: no prompt review jobs, no PROMPT cards, no prompt issue table
    min_chars: int = 40
    context_prompts: int = 3
    rewrite_max_words: int = 120
    input_prompt_chars: int = 4000  # cut for the prompt sent to a job
    input_previous_chars: int = 1000  # cut for each previous_prompts item


@dataclass
class LessonConfig:
    max_words: int = 90
    snippet_max_lines: int = 8
    max_pitfalls: int = 2
    topics_limit: int = 200


@dataclass
class CaptureConfig:
    exclude_globs: list[str] = field(
        default_factory=lambda: [".env*", "*.pem", "*.key", "*.lock", "node_modules/**", "dist/**", "*.min.*"]
    )
    max_chars_per_file: int = 6000
    max_chars_total: int = 24000


@dataclass
class SpoolConfig:
    poll_ms: int = 300
    stop_settle_ms: int = 1500
    deferred_timeout_s: float = 600


@dataclass
class StoreConfig:
    retention_days: int = 0  # 0 = keep forever
    max_prompt_chars: int = 2000


@dataclass
class Config:
    lang: str = "en"
    evaluator: EvaluatorConfig = field(default_factory=EvaluatorConfig)
    models: ModelsConfig = field(default_factory=ModelsConfig)
    prompt_review: PromptReviewConfig = field(default_factory=PromptReviewConfig)
    lesson: LessonConfig = field(default_factory=LessonConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    spool: SpoolConfig = field(default_factory=SpoolConfig)
    store: StoreConfig = field(default_factory=StoreConfig)


def default_lang(env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return "tr" if env.get("LANG", "").lower().startswith("tr") else "en"


def _check_type(name: str, value: Any, default: Any) -> Any:
    if isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, float):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
        value = float(value) if ok else value
    elif isinstance(default, int):
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif isinstance(default, list):
        ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
    else:
        ok = isinstance(value, type(default))
    if not ok:
        raise ConfigError(f"{name}: expected {type(default).__name__}, got {value!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value < 0:
        raise ConfigError(f"{name}: must not be negative")
    return value


def _apply(obj: Any, data: dict[str, Any], prefix: str) -> None:
    known = {f.name: f for f in fields(obj)}
    for key, value in data.items():
        name = f"{prefix}{key}"
        if key not in known:
            raise ConfigError(f"unknown setting: {name}")
        current = getattr(obj, key)
        if is_dataclass(current):
            if not isinstance(value, dict):
                raise ConfigError(f"[{name}] must be a table")
            _apply(current, value, f"{name}.")
        else:
            setattr(obj, key, _check_type(name, value, current))


def load_config(path: Path | None = None, env: dict[str, str] | None = None) -> Config:
    path = path or (paths.aftercode_home() / "config.toml")
    cfg = Config(lang=default_lang(env))
    if not path.exists():
        return cfg
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path.name}: {exc}") from exc
    _apply(cfg, data, "")
    if cfg.lang not in ("tr", "en"):
        raise ConfigError('lang: must be "tr" or "en"')
    if cfg.evaluator.auth not in ("plan", "api_key"):
        raise ConfigError('evaluator.auth: must be "plan" or "api_key"')
    if cfg.evaluator.max_parallel < 1:
        raise ConfigError("evaluator.max_parallel: must be at least 1")
    return cfg
