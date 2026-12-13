"""Evaluator interface and the ``claude -p`` implementation.

Everything that needs an evaluation depends on the ``Evaluator`` protocol.
Tests pass a fake; only ``ClaudeCliEvaluator`` ever starts a real process.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from . import paths


@dataclass(frozen=True)
class EvalRequest:
    kind: str  # "prompt_review" | "lesson" | "doctor"
    model: str  # alias: haiku | sonnet | opus | fable
    system_prompt: str
    schema: dict[str, Any]
    payload: dict[str, Any]


@dataclass(frozen=True)
class EvalResult:
    ok: bool
    output: dict[str, Any] | None
    cost_usd: float | None
    duration_ms: int
    error: str | None = None
    auth_error: bool = False


class Evaluator(Protocol):
    def evaluate(self, request: EvalRequest) -> EvalResult: ...


class AuthConfigError(RuntimeError):
    pass


USER_PROMPT = "Evaluate the JSON payload on stdin."
# `api_error` values that mean the CLI has no usable login. "no_credential": verified
# with claude 2.1.346 and an empty CLAUDE_CONFIG_DIR.
AUTH_API_ERRORS = frozenset({"no_credential"})



class ClaudeCliEvaluator:
    """Runs one job through the fixed ``claude -p`` command."""

    def __init__(
        self,
        auth: str = "plan",
        timeout_s: float = 60,
        claude_bin: str = "claude",
        sandbox: Path | None = None,
    ) -> None:
        if auth not in ("plan", "api_key"):
            raise ValueError(f"unknown evaluator.auth: {auth!r}")
        self.auth = auth
        self.timeout_s = timeout_s
        self.claude_bin = claude_bin
        self.sandbox = sandbox

    def build_command(self, request: EvalRequest, prompt_file: str) -> list[str]:
        cmd = [
            self.claude_bin, "-p", USER_PROMPT,
            "--model", request.model,
            "--system-prompt-file", prompt_file,
            "--output-format", "json",
            "--json-schema", json.dumps(request.schema, separators=(",", ":")),
            "--tools", "",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--settings", '{"disableAllHooks": true}',
        ]
        if self.auth == "api_key":
            cmd.append("--bare")  # bare mode never reads the plan login
        return cmd

    def build_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["AFTERCODE_CHILD"] = "1"  # emitter recursion lock
        env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"  # no CLAUDE.md in the child
        if self.auth == "api_key" and not env.get("ANTHROPIC_API_KEY"):
            raise AuthConfigError("evaluator.auth = \"api_key\" needs ANTHROPIC_API_KEY")
        return env

    def evaluate(self, request: EvalRequest) -> EvalResult:
        start = time.monotonic()

        def done(**kw: Any) -> EvalResult:
            kw.setdefault("output", None)
            kw.setdefault("cost_usd", None)
            return EvalResult(duration_ms=int((time.monotonic() - start) * 1000), **kw)

        try:
            env = self.build_env()
        except AuthConfigError as exc:
            return done(ok=False, error=str(exc), auth_error=True)

        sandbox = self.sandbox or paths.ensure_dir(paths.sandbox_dir())
        sandbox.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", suffix=".md", prefix="aftercode-sp-", encoding="utf-8") as sp:
            sp.write(request.system_prompt)
            sp.flush()
            try:
                proc = subprocess.run(
                    self.build_command(request, sp.name),
                    input=json.dumps(request.payload, ensure_ascii=False),
                    cwd=sandbox,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_s,
                )
            except FileNotFoundError:
                return done(ok=False, error=f"{self.claude_bin!r} not found on PATH")
            except subprocess.TimeoutExpired:
                return done(ok=False, error=f"timed out after {self.timeout_s:g}s")
        return parse_result(proc.returncode, proc.stdout, proc.stderr, done)


def parse_result(returncode: int, stdout: str, stderr: str, done: Any) -> EvalResult:
    data: dict[str, Any] | None = None
    try:
        parsed = json.loads(stdout) if stdout.strip() else None
        data = parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        data = None
    cost = data.get("total_cost_usd") if data else None
    cost = float(cost) if isinstance(cost, (int, float)) else None
    structured = data.get("structured_output") if data else None
    if returncode == 0 and isinstance(structured, dict):
        return done(ok=True, output=structured, cost_usd=cost)
    detail = ""
    if data and isinstance(data.get("result"), str):
        detail = data["result"]
    detail = (detail or stderr or stdout).strip()[:500]
    reason = f"exit code {returncode}" if returncode != 0 else "no structured_output"
    # Only the value seen in a real run is classified. An expired
    # login is not verified yet and stays a plain error.
    auth_error = bool(data) and data.get("api_error") in AUTH_API_ERRORS
    return done(ok=False, cost_usd=cost, error=f"{reason}: {detail}" if detail else reason, auth_error=auth_error)
