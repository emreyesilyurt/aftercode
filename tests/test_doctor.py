"""aftercode doctor with a fake `claude` and a fake evaluator."""

from __future__ import annotations

from pathlib import Path

from aftercode import doctor, install
from aftercode.evaluator import EvalRequest, EvalResult


class FakeEvaluator:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.requests: list[EvalRequest] = []

    def evaluate(self, request: EvalRequest) -> EvalResult:
        self.requests.append(request)
        if self.ok:
            return EvalResult(ok=True, output={"ok": True}, cost_usd=0.0005, duration_ms=1200)
        return EvalResult(ok=False, output=None, cost_usd=None, duration_ms=10, error="exit code 1: nope")


def fake_claude(tmp_path: Path, version: str) -> str:
    script = tmp_path / "claude"
    script.write_text(f"#!/bin/sh\necho '{version} (Claude Code)'\n")
    script.chmod(0o755)
    return str(script)


def run(tmp_path: Path, version: str = "2.1.346", ok: bool = True) -> tuple[int, str, FakeEvaluator]:
    lines: list[str] = []
    ev = FakeEvaluator(ok)
    code = doctor.run_doctor(lines.append, ev, claude_bin=fake_claude(tmp_path, version))
    return code, "\n".join(lines), ev


def installed() -> None:
    install.run_install(lambda q: True, lambda s: None)


def test_all_green_after_install(tmp_path: Path) -> None:
    installed()
    code, out, ev = run(tmp_path)
    assert code == 0, out
    assert out.count("[OK  ]") == 5
    assert len(ev.requests) == 1 and ev.requests[0].kind == "doctor"


def test_older_claude_warns_but_does_not_fail(tmp_path: Path) -> None:
    installed()
    code, out, _ = run(tmp_path, version="2.1.100")
    assert code == 0
    assert "[WARN] claude" in out and "older than the tested version 2.1.346" in out


def test_newer_claude_is_ok(tmp_path: Path) -> None:
    installed()
    code, out, _ = run(tmp_path, version="2.2.0")
    assert code == 0 and "[OK  ] claude" in out


def test_missing_hooks_and_emitter_fail(tmp_path: Path) -> None:
    code, out, _ = run(tmp_path)
    assert code == 1
    assert "[FAIL] hooks" in out and "[FAIL] emitter" in out


def test_auth_failure_fails(tmp_path: Path) -> None:
    installed()
    code, out, _ = run(tmp_path, ok=False)
    assert code == 1 and "[FAIL] auth" in out


def test_missing_claude_skips_auth(tmp_path: Path) -> None:
    installed()
    lines: list[str] = []
    ev = FakeEvaluator()
    code = doctor.run_doctor(lines.append, ev, claude_bin=str(tmp_path / "missing"))
    assert code == 1
    assert ev.requests == []
    assert "skipped" in "\n".join(lines)
