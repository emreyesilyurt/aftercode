"""Textual UI. ``run()`` is the ``aftercode`` entry point without a subcommand."""

from __future__ import annotations

import sys


def run() -> int:
    from ..config import ConfigError, load_config
    from ..evaluator import ClaudeCliEvaluator
    from ..monitor import AlreadyRunning, Monitor, setup_logging
    from ..store import Store
    from .app import AftercodeApp

    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"error: config.toml: {exc}", file=sys.stderr)
        return 1
    setup_logging()
    evaluator = ClaudeCliEvaluator(auth=cfg.evaluator.auth, timeout_s=cfg.evaluator.timeout_s)
    monitor = Monitor(cfg, Store(), evaluator)
    try:
        monitor.start()
    except AlreadyRunning as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        AftercodeApp(monitor, auth_mode=cfg.evaluator.auth).run()
    finally:
        monitor.stop()
    return 0
