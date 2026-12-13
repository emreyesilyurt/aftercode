"""Clipboard for the `c` key: `pbcopy` on macOS, OSC 52 through the terminal otherwise."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from typing import Callable

log = logging.getLogger("aftercode")

PBCOPY_TIMEOUT_S = 2


def find_pbcopy() -> str | None:
    return shutil.which("pbcopy") if sys.platform == "darwin" else None


def copy_text(text: str, fallback: Callable[[str], None]) -> str:
    """Copy ``text``; return the method used: ``pbcopy`` or ``osc52``."""
    exe = find_pbcopy()
    if exe:
        try:
            subprocess.run(
                [exe],
                input=text.encode("utf-8"),
                # pbcopy decodes stdin by locale; force UTF-8 so non-ASCII text survives.
                env={**os.environ, "LANG": "en_US.UTF-8"},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=PBCOPY_TIMEOUT_S,
                check=True,
            )
            return "pbcopy"
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("pbcopy failed (%s); falling back to OSC 52", type(exc).__name__)
    fallback(text)
    return "osc52"
