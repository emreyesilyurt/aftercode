"""Spool consumer and ``aftercode replay`` feeder."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from . import paths

log = logging.getLogger("aftercode.spool")


class Spool:
    def __init__(self, directory: Path | None = None) -> None:
        self.dir = directory or paths.spool_dir()

    def ensure(self) -> None:
        paths.ensure_dir(self.dir)

    def clear(self) -> int:
        """Delete leftovers from an earlier run. Returns the number removed."""
        n = 0
        for f in self.dir.iterdir() if self.dir.exists() else ():
            if f.is_file():
                f.unlink(missing_ok=True)
                n += 1
        return n

    def take(self) -> list[Any]:
        """Read, delete and return finished payloads in arrival order. Unparseable files are dropped."""
        if not self.dir.exists():
            return []
        entries = []
        for f in self.dir.iterdir():
            if f.name.startswith(".") or f.suffix != ".json":
                continue  # .tmp-* files are still being written
            try:
                entries.append((f.stat().st_mtime_ns, f.name, f))
            except FileNotFoundError:
                continue
        out: list[Any] = []
        for _, _, f in sorted(entries):
            try:
                raw = f.read_bytes()
            except FileNotFoundError:
                continue
            finally:
                f.unlink(missing_ok=True)
            try:
                out.append(json.loads(raw))
            except (json.JSONDecodeError, UnicodeDecodeError):
                log.warning("dropped unparseable spool file %s (%d bytes)", f.name, len(raw))
        return out


def replay(source: Path, spool_dir: Path | None = None) -> int:
    """Copy the ``*.json`` files of ``source`` into the spool in name order. Returns the count."""
    files = sorted(p for p in source.iterdir() if p.is_file() and p.suffix == ".json")
    target = spool_dir or paths.spool_dir()
    paths.ensure_dir(target) if spool_dir is None else target.mkdir(parents=True, exist_ok=True)
    base_ns = time.time_ns()
    for i, src in enumerate(files):
        fd, tmp = tempfile.mkstemp(dir=target, prefix=".tmp-")
        with os.fdopen(fd, "wb") as fh:
            fh.write(src.read_bytes())
        final = target / f"replay-{base_ns}-{i:04d}.json"
        os.replace(tmp, final)
        stamp = base_ns + i * 1_000_000  # strictly increasing mtimes keep the file order
        os.utime(final, ns=(stamp, stamp))
    return len(files)
