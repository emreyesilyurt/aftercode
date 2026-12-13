"""Headless monitor core: spool → turn tracker → engine.

The TUI drives ``poll()`` on a timer and renders the cards; tests
and ``replay`` checks drive it directly.
"""

from __future__ import annotations

import logging
import time
from typing import Callable

from . import paths, pidfile
from .config import Config
from .engine import Card, Engine
from .evaluator import Evaluator
from .events import IgnoredEvent, parse_event
from .spool import Spool
from .store import Store
from .turns import TurnTracker

log = logging.getLogger("aftercode.monitor")


class AlreadyRunning(RuntimeError):
    pass


def setup_logging() -> None:
    paths.ensure_home()
    handler = logging.FileHandler(paths.aftercode_home() / "aftercode.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("aftercode")
    root.addHandler(handler)
    root.setLevel(logging.INFO)


class Monitor:
    def __init__(
        self,
        cfg: Config,
        store: Store,
        evaluator: Evaluator,
        on_card: Callable[[Card], None] = lambda c: None,
        on_state: Callable[[], None] = lambda: None,
        clock: Callable[[], float] = time.monotonic,
        spool: Spool | None = None,
    ) -> None:
        self.cfg = cfg
        self.clock = clock
        self.spool = spool or Spool()
        self.tracker = TurnTracker(
            stop_settle_s=cfg.spool.stop_settle_ms / 1000,
            deferred_timeout_s=cfg.spool.deferred_timeout_s,
            context_prompts=cfg.prompt_review.context_prompts,
        )
        self.engine = Engine(cfg, store, evaluator, on_card=on_card, on_state=on_state)
        self.sessions: set[str] = set()
        self._owns_pidfile = False

    def start(self, write_pidfile: bool = True) -> None:
        """Claim the pidfile, clear stale spool files and prune old rows."""
        if write_pidfile:
            other = pidfile.live_monitor_pid()
            if other is not None:
                raise AlreadyRunning(f"another aftercode monitor is running (pid {other})")
            pidfile.write_pidfile()
            self._owns_pidfile = True
        self.spool.ensure()
        removed = self.spool.clear()
        if removed:
            log.info("removed %d stale spool files", removed)
        self.engine.store.prune(self.cfg.store.retention_days)

    def stop(self) -> None:
        self.engine.stop_workers()
        if self._owns_pidfile:
            pidfile.remove_pidfile()
            self._owns_pidfile = False

    def poll(self) -> int:
        """Consume new spool files and due timers. Returns the number of jobs submitted."""
        submitted = 0
        for payload in self.spool.take():
            event = parse_event(payload)
            if isinstance(event, IgnoredEvent):
                log.info("ignored event: %s", event.reason)
                continue
            self.sessions.add(event.session_id)
            for request in self.tracker.handle(event, self.clock()):
                submitted += self.engine.submit(request) is not None
        for request in self.tracker.tick(self.clock()):
            submitted += self.engine.submit(request) is not None
        return submitted
