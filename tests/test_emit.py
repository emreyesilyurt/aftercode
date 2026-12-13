"""Emitter contract: recursion lock, monitor check, spool write, silence, exit code."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from aftercode import pidfile

EMIT = Path(__file__).parents[1] / "src" / "aftercode" / "emit" / "aftercode-emit"
PAYLOAD = b'{"hook_event_name": "UserPromptSubmit", "prompt": "hello \xc3\xa7"}\n'
NOT_OUR_START = "Thu Jan 1 00:00:00 1970"


def run_emit(home: Path, stdin: bytes = PAYLOAD, env: dict[str, str] | None = None,
             path: str | None = None) -> subprocess.CompletedProcess[bytes]:
    full_env = {"HOME": str(home), "PATH": path if path is not None else os.environ["PATH"]}
    full_env.update(env or {})
    return subprocess.run(["/bin/sh", str(EMIT)], input=stdin, env=full_env, capture_output=True, timeout=10)


def start_monitor(home: Path, content: str | None = None) -> Path:
    """Create the spool and a pidfile; by default one that names this test process."""
    base = home / ".aftercode"
    spool = base / "spool"
    spool.mkdir(parents=True)
    if content is None:
        content = f"{os.getpid()}\n{pidfile.process_start(os.getpid())}\n"
    (base / "monitor.pid").write_text(content)
    return spool


def dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def spool_files(spool: Path) -> list[Path]:
    return sorted(spool.iterdir()) if spool.exists() else []


def assert_silent_success(proc: subprocess.CompletedProcess[bytes]) -> None:
    assert proc.returncode == 0
    assert proc.stdout == b""
    assert proc.stderr == b""


# 1. AFTERCODE_CHILD=1 exits at once.
def test_child_session_writes_nothing(home: Path) -> None:
    spool = start_monitor(home)
    proc = run_emit(home, env={"AFTERCODE_CHILD": "1"})
    assert_silent_success(proc)
    assert spool_files(spool) == []


# 2. No pid file, or the PID is not a live monitor: exit at once.
def test_no_pid_file_writes_nothing(home: Path) -> None:
    proc = run_emit(home)
    assert_silent_success(proc)
    assert not (home / ".aftercode").exists()


@pytest.mark.parametrize("pid", ["dead", "", "abc", "0", "1", "-5", "12 34"])
def test_dead_or_invalid_pid_writes_nothing(home: Path, pid: str) -> None:
    pid = str(dead_pid()) if pid == "dead" else pid
    spool = start_monitor(home, f"{pid}\n{NOT_OUR_START}\n")
    assert_silent_success(run_emit(home))
    assert spool_files(spool) == []


def test_reused_pid_is_not_a_live_monitor(home: Path) -> None:
    """The PID is alive but belongs to a process that started at another time (stale pidfile)."""
    spool = start_monitor(home, f"{os.getpid()}\n{NOT_OUR_START}\n")
    assert_silent_success(run_emit(home))
    assert spool_files(spool) == []


@pytest.mark.parametrize("content", ["{pid}\n", "{pid}", "{pid}\n\n"])
def test_pidfile_without_start_time_writes_nothing(home: Path, content: str) -> None:
    spool = start_monitor(home, content.format(pid=os.getpid()))
    assert_silent_success(run_emit(home))
    assert spool_files(spool) == []


def test_start_time_whitespace_is_normalised(home: Path) -> None:
    start = pidfile.process_start(os.getpid())
    assert start
    spool = start_monitor(home, f"{os.getpid()}\n  {start.replace(' ', '   ')}  ")  # no trailing newline
    assert_silent_success(run_emit(home))
    assert len(spool_files(spool)) == 1


def test_pidfile_written_by_python_is_accepted(home: Path) -> None:
    spool = home / ".aftercode" / "spool"
    spool.mkdir(parents=True)
    pidfile.write_pidfile()
    assert_silent_success(run_emit(home))
    assert len(spool_files(spool)) == 1


# 3. stdin goes to .tmp-* and is renamed to *.json.
def test_live_monitor_spools_payload(home: Path) -> None:
    spool = start_monitor(home)
    proc = run_emit(home)
    assert_silent_success(proc)
    files = spool_files(spool)
    assert len(files) == 1
    assert files[0].suffix == ".json"
    assert not files[0].name.startswith(".")
    assert files[0].read_bytes() == PAYLOAD


def test_each_event_gets_its_own_file(home: Path) -> None:
    spool = start_monitor(home)
    for i in range(5):
        assert_silent_success(run_emit(home, stdin=b'{"n": %d}' % i))
    files = spool_files(spool)
    assert len(files) == 5
    assert sorted(f.read_bytes() for f in files) == [b'{"n": %d}' % i for i in range(5)]


# 4. No JSON parsing, no external dependencies.
def test_payload_is_copied_verbatim_without_parsing(home: Path) -> None:
    spool = start_monitor(home)
    raw = b"not json at all \x00\xff{"
    assert_silent_success(run_emit(home, stdin=raw))
    [f] = spool_files(spool)
    assert f.read_bytes() == raw


def test_runs_with_only_basic_utilities_on_path(home: Path, tmp_path: Path) -> None:
    allowed = tmp_path / "bin"
    allowed.mkdir()
    for tool in ("cat", "mktemp", "mv", "rm", "date", "ps"):
        found = shutil.which(tool)
        assert found, tool
        (allowed / tool).symlink_to(found)
    spool = start_monitor(home)
    assert_silent_success(run_emit(home, path=str(allowed)))
    [f] = spool_files(spool)
    assert f.read_bytes() == PAYLOAD


def test_script_has_no_interpreter_or_json_tool() -> None:
    text = EMIT.read_text()
    assert text.startswith("#!/bin/sh\n")
    for tool in ("python", "jq", "node", "perl", "ruby"):
        assert tool not in text


# 5. Nothing on stdout/stderr and exit 0, even when writing fails.
def test_missing_spool_dir_is_silent(home: Path) -> None:
    spool = start_monitor(home)
    spool.rmdir()
    assert_silent_success(run_emit(home))
    assert not spool.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_unwritable_spool_is_silent(home: Path) -> None:
    spool = start_monitor(home)
    spool.chmod(0o500)
    try:
        assert_silent_success(run_emit(home))
        assert spool_files(spool) == []
    finally:
        spool.chmod(0o700)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_unreadable_pidfile_is_silent(home: Path) -> None:
    spool = start_monitor(home)
    pf = home / ".aftercode" / "monitor.pid"
    pf.chmod(0o000)
    try:
        assert_silent_success(run_emit(home))
        assert spool_files(spool) == []
    finally:
        pf.chmod(0o600)


def test_empty_stdin_is_silent(home: Path) -> None:
    spool = start_monitor(home)
    assert_silent_success(run_emit(home, stdin=b""))
    assert len(spool_files(spool)) <= 1
    assert not any(f.name.startswith(".tmp-") for f in spool_files(spool))
