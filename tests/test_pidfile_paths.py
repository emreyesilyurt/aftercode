"""Monitor pidfile and ~/.aftercode permissions."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from aftercode import install, paths, pidfile


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def test_write_and_read_pidfile(home: Path) -> None:
    pidfile.write_pidfile()
    pid, start = pidfile.read_pidfile()  # type: ignore[misc]
    assert pid == os.getpid()
    assert start == pidfile.process_start(os.getpid())
    assert pidfile.live_monitor_pid() == os.getpid()


def test_stale_pidfile_is_not_live(home: Path) -> None:
    paths.ensure_home()
    paths.pid_file().write_text(f"{os.getpid()}\nThu Jan 1 00:00:00 1970\n")
    assert pidfile.live_monitor_pid() is None


def test_dead_pid_is_not_live(home: Path) -> None:
    proc = subprocess.Popen(["true"])
    proc.wait()
    paths.ensure_home()
    paths.pid_file().write_text(f"{proc.pid}\nThu Jan 1 00:00:00 1970\n")
    assert pidfile.live_monitor_pid() is None
    assert pidfile.process_start(proc.pid) is None


def test_remove_pidfile_only_removes_own(home: Path) -> None:
    paths.ensure_home()
    paths.pid_file().write_text("12345\nThu Jan 1 00:00:00 1970\n")
    pidfile.remove_pidfile()
    assert paths.pid_file().exists()
    pidfile.write_pidfile()
    pidfile.remove_pidfile()
    assert not paths.pid_file().exists()


def test_new_home_is_0700(home: Path) -> None:
    paths.ensure_dir(paths.spool_dir())
    assert mode(paths.aftercode_home()) == 0o700
    assert mode(paths.spool_dir()) == 0o700


def test_existing_home_is_tightened(home: Path) -> None:
    paths.aftercode_home().mkdir(mode=0o755)
    paths.aftercode_home().chmod(0o755)
    paths.ensure_home()
    assert mode(paths.aftercode_home()) == 0o700


def test_install_creates_private_home(home: Path) -> None:
    paths.aftercode_home().mkdir()
    paths.aftercode_home().chmod(0o755)
    assert install.run_install(lambda q: True, lambda s: None) == 0
    assert mode(paths.aftercode_home()) == 0o700
    assert mode(paths.bin_dir()) == 0o700
    assert mode(paths.spool_dir()) == 0o700


def test_pidfile_write_tightens_home(home: Path) -> None:
    paths.aftercode_home().mkdir()
    paths.aftercode_home().chmod(0o777)
    pidfile.write_pidfile()
    assert mode(paths.aftercode_home()) == 0o700
