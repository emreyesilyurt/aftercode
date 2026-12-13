"""``aftercode doctor``.

Checks: Claude Code version, hook registration, emitter, spool writability,
and auth through one real evaluator call.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import hooks, install, paths
from .evaluator import EvalRequest, Evaluator

# The Claude Code version aftercode was tested with. Older versions
# get a warning, never a block.
TESTED_WITH = (2, 1, 346)

OK, WARN, FAIL = "ok", "warn", "fail"

AUTH_CHECK = EvalRequest(
    kind="doctor",
    model="haiku",
    system_prompt="You are a health check. Return ok set to true.",
    schema={
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    },
    payload={"kind": "doctor"},
)


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str


def _fmt(v: tuple[int, ...]) -> str:
    return ".".join(map(str, v))


def check_claude_version(claude_bin: str = "claude") -> Check:
    try:
        proc = subprocess.run([claude_bin, "--version"], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return Check("claude", FAIL, f"{claude_bin!r} not found on PATH")
    except subprocess.TimeoutExpired:
        return Check("claude", FAIL, "`claude --version` timed out")
    out = (proc.stdout or proc.stderr).strip()
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    if proc.returncode != 0 or not m:
        return Check("claude", FAIL, f"could not read the version: {out[:200]!r}")
    found = tuple(int(x) for x in m.groups())
    if found < TESTED_WITH:
        return Check("claude", WARN, f"{_fmt(found)} is older than the tested version {_fmt(TESTED_WITH)}")
    return Check("claude", OK, f"{_fmt(found)} (tested with {_fmt(TESTED_WITH)})")


def check_hooks(settings_path: Path | None = None) -> Check:
    settings_path = settings_path or paths.claude_settings_path()
    try:
        _, data = install.load_settings(settings_path)
    except hooks.SettingsError as exc:
        return Check("hooks", FAIL, str(exc))
    if hooks.is_installed(data, str(paths.emit_path())):
        return Check("hooks", OK, f"registered in {install._tilde(settings_path)}")
    return Check("hooks", FAIL, "not registered; run `aftercode install`")


def check_emitter() -> Check:
    dest = paths.emit_path()
    if not dest.exists():
        return Check("emitter", FAIL, f"{install._tilde(dest)} is missing; run `aftercode install`")
    if not os.access(dest, os.X_OK):
        return Check("emitter", FAIL, f"{install._tilde(dest)} is not executable; run `aftercode install`")
    if dest.read_bytes() != install.packaged_emitter_bytes():
        return Check("emitter", WARN, "differs from the packaged version; run `aftercode install`")
    return Check("emitter", OK, install._tilde(dest))


def check_spool() -> Check:
    spool = paths.spool_dir()
    try:
        paths.ensure_dir(spool)
        with tempfile.NamedTemporaryFile(dir=spool, prefix=".doctor-"):
            pass
    except OSError as exc:
        return Check("spool", FAIL, f"{install._tilde(spool)} is not writable: {exc}")
    return Check("spool", OK, f"{install._tilde(spool)} is writable")


def check_auth(evaluator: Evaluator) -> Check:
    result = evaluator.evaluate(AUTH_CHECK)
    if result.ok:
        cost = f", ${result.cost_usd:.4f}" if result.cost_usd is not None else ""
        return Check("auth", OK, f"test call succeeded ({result.duration_ms} ms{cost})")
    return Check("auth", FAIL, f"test call failed: {result.error}")


def run_doctor(
    echo: Callable[[str], None],
    evaluator: Evaluator,
    claude_bin: str = "claude",
    settings_path: Path | None = None,
) -> int:
    checks = [check_claude_version(claude_bin), check_hooks(settings_path), check_emitter(), check_spool()]
    if checks[0].status == FAIL:
        checks.append(Check("auth", FAIL, "skipped: claude is not available"))
    else:
        checks.append(check_auth(evaluator))
    for c in checks:
        echo(f"[{c.status.upper():4}] {c.name:8} {c.detail}")
    return 1 if any(c.status == FAIL for c in checks) else 0
