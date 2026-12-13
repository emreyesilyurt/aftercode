"""ClaudeCliEvaluator against a fake `claude` executable (no real calls)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aftercode.evaluator import ClaudeCliEvaluator, EvalRequest

from .conftest import FIXTURES

REQ = EvalRequest(
    kind="prompt_review",
    model="haiku",
    system_prompt="You review prompts.",
    schema={"type": "object", "properties": {"verdict": {"type": "string"}}},
    payload=json.loads((FIXTURES / "evaluator" / "prompt_review_job.json").read_text()),
)


def fake_claude(tmp_path: Path, stdout_file: Path | None, exit_code: int = 0, sleep: float = 0) -> Path:
    """A fake `claude` that records argv, env, cwd and stdin, then prints a canned result."""
    rec = tmp_path / "rec"
    rec.mkdir(exist_ok=True)
    script = tmp_path / "claude"
    out = f'cat "{stdout_file}"' if stdout_file else ":"
    script.write_text(
        "#!/bin/sh\n"
        f'for a in "$@"; do printf "%s\\n" "$a"; done > "{rec}/argv"\n'
        f'pwd > "{rec}/cwd"\n'
        f'printf "%s|%s" "$AFTERCODE_CHILD" "$CLAUDE_CODE_DISABLE_CLAUDE_MDS" > "{rec}/env"\n'
        f'cat > "{rec}/stdin"\n'
        f"sleep {sleep}\n"
        f"{out}\n"
        f"exit {exit_code}\n"
    )
    script.chmod(0o755)
    return script


def test_command_matches_spec_section_4() -> None:
    cmd = ClaudeCliEvaluator().build_command(REQ, "/tmp/sp.md")
    assert cmd == [
        "claude", "-p", "Evaluate the JSON payload on stdin.",
        "--model", "haiku",
        "--system-prompt-file", "/tmp/sp.md",
        "--output-format", "json",
        "--json-schema", json.dumps(REQ.schema, separators=(",", ":")),
        "--tools", "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--settings", '{"disableAllHooks": true}',
    ]
    assert "--bare" not in cmd


def test_api_key_mode_adds_bare_and_needs_key(monkeypatch: pytest.MonkeyPatch) -> None:
    ev = ClaudeCliEvaluator(auth="api_key")
    assert ev.build_command(REQ, "/tmp/sp.md")[-1] == "--bare"
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    result = ev.evaluate(REQ)
    assert not result.ok and result.auth_error
    assert "ANTHROPIC_API_KEY" in (result.error or "")


def test_child_env_has_both_locks() -> None:
    env = ClaudeCliEvaluator().build_env()
    assert env["AFTERCODE_CHILD"] == "1"
    assert env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"


def test_success_parses_structured_output(tmp_path: Path, home: Path) -> None:
    fixture = FIXTURES / "evaluator" / "prompt_review_improve.json"
    ev = ClaudeCliEvaluator(claude_bin=str(fake_claude(tmp_path, fixture)))
    result = ev.evaluate(REQ)
    expected = json.loads(fixture.read_text())
    assert result.ok
    assert result.output == expected["structured_output"]
    assert result.cost_usd == pytest.approx(expected["total_cost_usd"])

    rec = tmp_path / "rec"
    assert json.loads((rec / "stdin").read_text()) == REQ.payload
    assert Path((rec / "cwd").read_text().strip()).resolve() == (home / ".aftercode" / "sandbox").resolve()
    assert (rec / "env").read_text() == "1|1"
    argv = (rec / "argv").read_text().splitlines()
    assert argv[argv.index("--system-prompt-file") + 1].endswith(".md")
    assert list((home / ".aftercode" / "sandbox").iterdir()) == []  # sandbox stays empty


def test_missing_structured_output_is_failure(tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    out.write_text(json.dumps({"type": "result", "is_error": True, "result": "schema failed", "total_cost_usd": 0.01}))
    result = ClaudeCliEvaluator(claude_bin=str(fake_claude(tmp_path, out))).evaluate(REQ)
    assert not result.ok
    assert result.cost_usd == 0.01
    assert "no structured_output" in (result.error or "")


def test_nonzero_exit_is_failure_even_with_output(tmp_path: Path) -> None:
    fixture = FIXTURES / "evaluator" / "prompt_review_improve.json"
    result = ClaudeCliEvaluator(claude_bin=str(fake_claude(tmp_path, fixture, exit_code=1))).evaluate(REQ)
    assert not result.ok
    assert "exit code 1" in (result.error or "")


def test_timeout_is_failure(tmp_path: Path) -> None:
    ev = ClaudeCliEvaluator(claude_bin=str(fake_claude(tmp_path, None, sleep=5)), timeout_s=0.5)
    result = ev.evaluate(REQ)
    assert not result.ok
    assert "timed out" in (result.error or "")


def test_missing_binary_is_failure(tmp_path: Path) -> None:
    result = ClaudeCliEvaluator(claude_bin=str(tmp_path / "nope")).evaluate(REQ)
    assert not result.ok
    assert "not found" in (result.error or "")


def test_real_not_logged_in_output_is_an_auth_error(tmp_path: Path) -> None:
    """Fixture: real `claude -p` output with no login."""
    fx = json.loads((FIXTURES / "evaluator" / "not_logged_in.json").read_text())
    out = tmp_path / "out.json"
    out.write_text(json.dumps(fx["stdout"]))
    result = ClaudeCliEvaluator(claude_bin=str(fake_claude(tmp_path, out, exit_code=fx["returncode"]))).evaluate(REQ)
    assert not result.ok and result.auth_error
    assert "Not logged in" in (result.error or "") and result.cost_usd == 0


def test_other_api_errors_are_not_auth_errors(tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    out.write_text(json.dumps({"type": "result", "is_error": True, "api_error": "overloaded", "result": "busy"}))
    result = ClaudeCliEvaluator(claude_bin=str(fake_claude(tmp_path, out, exit_code=1))).evaluate(REQ)
    assert not result.ok and not result.auth_error
