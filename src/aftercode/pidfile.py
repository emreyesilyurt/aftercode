"""Monitor pidfile.

The pidfile holds two lines: the monitor's PID and its start time as printed
by ``LC_ALL=C ps -o lstart= -p <pid>`` with whitespace collapsed. The emitter
runs the same ``ps`` command and spools only when both match, so a PID that
the OS reused for another process after a monitor crash is not mistaken for
a live monitor.
"""

from __future__ import annotations

import os
import subprocess
import tempfile

from . import paths


def process_start(pid: int) -> str | None:
    """Start time of ``pid`` in the exact form the emitter compares, or None."""
    try:
        proc = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            env={**os.environ, "LC_ALL": "C"},
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    token = " ".join(proc.stdout.split())
    return token if proc.returncode == 0 and token else None


def write_pidfile(pid: int | None = None) -> None:
    pid = os.getpid() if pid is None else pid
    start = process_start(pid)
    if start is None:
        raise RuntimeError(f"cannot read the start time of process {pid}")
    home = paths.ensure_home()
    fd, tmp = tempfile.mkstemp(dir=home, prefix=".monitor.pid.")
    with os.fdopen(fd, "w") as fh:
        fh.write(f"{pid}\n{start}\n")
    os.replace(tmp, paths.pid_file())


def read_pidfile() -> tuple[int, str] | None:
    try:
        lines = paths.pid_file().read_text().splitlines()
    except (FileNotFoundError, UnicodeDecodeError):
        return None
    if len(lines) < 2 or not lines[0].isdigit():
        return None
    return int(lines[0]), " ".join(lines[1].split())


def live_monitor_pid() -> int | None:
    """PID of the running monitor, or None if the pidfile is missing or stale."""
    entry = read_pidfile()
    if entry is None:
        return None
    pid, start = entry
    return pid if pid > 1 and process_start(pid) == start else None


def remove_pidfile() -> None:
    entry = read_pidfile()
    if entry is not None and entry[0] == os.getpid():
        paths.pid_file().unlink(missing_ok=True)
