"""Filesystem locations used by aftercode.

Every path derives from ``Path.home()``, which honours ``$HOME``; tests point
``$HOME`` at a temporary directory so they never touch the real files.
"""

from __future__ import annotations

from pathlib import Path

EMIT_NAME = "aftercode-emit"
# Marker used to recognise aftercode hook handlers in settings.json.
EMIT_MARKER = "/.aftercode/bin/" + EMIT_NAME

PRIVATE_MODE = 0o700


def aftercode_home() -> Path:
    return Path.home() / ".aftercode"


def bin_dir() -> Path:
    return aftercode_home() / "bin"


def emit_path() -> Path:
    return bin_dir() / EMIT_NAME


def spool_dir() -> Path:
    return aftercode_home() / "spool"


def sandbox_dir() -> Path:
    return aftercode_home() / "sandbox"


def pid_file() -> Path:
    return aftercode_home() / "monitor.pid"


def claude_settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def ensure_home() -> Path:
    """Create ``~/.aftercode`` with mode 0700, and tighten it if it already exists."""
    home = aftercode_home()
    home.mkdir(mode=PRIVATE_MODE, exist_ok=True)
    if home.stat().st_mode & 0o777 != PRIVATE_MODE:
        home.chmod(PRIVATE_MODE)
    return home


def ensure_dir(path: Path) -> Path:
    """Create a directory under ``~/.aftercode`` (mode 0700) after securing the root."""
    ensure_home()
    path.mkdir(mode=PRIVATE_MODE, parents=True, exist_ok=True)
    return path
