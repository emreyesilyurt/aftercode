"""``aftercode install`` / ``aftercode uninstall``.

Install copies the packaged emitter to ``~/.aftercode/bin/`` and merges the
aftercode hook block into ``~/.claude/settings.json``. Both commands show a
diff, ask for confirmation, back up settings.json before writing, and are
idempotent: a second run finds nothing to change and writes nothing.

Safety rules:
- If settings.json is a symlink, the link target is edited and the link is kept.
- The file is re-read right before writing; if it changed since the diff was
  shown, nothing is written.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any, Callable

from . import hooks, paths

Confirm = Callable[[str], bool]
Echo = Callable[[str], None]


class ConcurrentChangeError(RuntimeError):
    """settings.json changed between showing the diff and writing."""


@dataclass
class Plan:
    settings_path: Path  # the path the user knows (may be a symlink)
    target_path: Path  # the file that is actually read and written
    old_text: str | None  # None: file does not exist
    new_settings: dict[str, Any]
    emitter_needs_copy: bool

    @property
    def new_text(self) -> str:
        return dump_settings(self.new_settings)

    @property
    def settings_change(self) -> bool:
        if self.old_text is None:
            return True
        return json.loads(self.old_text) != self.new_settings

    @property
    def is_symlink(self) -> bool:
        return self.target_path != self.settings_path

    def describe_target(self) -> str:
        if self.is_symlink:
            return f"{_tilde(self.target_path)} (symlink target of {_tilde(self.settings_path)})"
        return _tilde(self.target_path)

    def diff(self) -> str:
        old = self.old_text if self.old_text is not None else ""
        return "".join(
            difflib.unified_diff(
                old.splitlines(keepends=True),
                self.new_text.splitlines(keepends=True),
                fromfile=f"{_tilde(self.target_path)} (current)",
                tofile=f"{_tilde(self.target_path)} (new)",
            )
        )


def dump_settings(settings: dict[str, Any]) -> str:
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def _tilde(path: Path) -> str:
    home = str(Path.home())
    s = str(path)
    return "~" + s[len(home):] if s == home or s.startswith(home + os.sep) else s


def packaged_emitter_bytes() -> bytes:
    return files("aftercode").joinpath("emit", paths.EMIT_NAME).read_bytes()


def resolve_target(settings_path: Path) -> Path:
    """Follow symlinks so writes go to the real file instead of replacing the link."""
    return Path(os.path.realpath(settings_path)) if settings_path.is_symlink() else settings_path


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def load_settings(path: Path) -> tuple[str | None, dict[str, Any]]:
    text = _read_text(path)
    if text is None:
        return None, {}
    try:
        data = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as exc:
        raise hooks.SettingsError(f"{_tilde(path)} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise hooks.SettingsError(f"{_tilde(path)} must contain a JSON object")
    return text, data


def _emitter_up_to_date(dest: Path) -> bool:
    try:
        return dest.read_bytes() == packaged_emitter_bytes() and os.access(dest, os.X_OK)
    except FileNotFoundError:
        return False


def plan_install(settings_path: Path | None = None) -> Plan:
    settings_path = settings_path or paths.claude_settings_path()
    target = resolve_target(settings_path)
    old_text, data = load_settings(target)
    new = hooks.merge(data, str(paths.emit_path()))
    return Plan(settings_path, target, old_text, new, not _emitter_up_to_date(paths.emit_path()))


def plan_uninstall(settings_path: Path | None = None) -> Plan:
    settings_path = settings_path or paths.claude_settings_path()
    target = resolve_target(settings_path)
    old_text, data = load_settings(target)
    new = data if old_text is None else hooks.remove(data)
    plan = Plan(settings_path, target, old_text, new, emitter_needs_copy=False)
    if old_text is None:
        plan.old_text = dump_settings(new)  # nothing to remove, nothing to create
    return plan


def backup_path(settings_path: Path, now: datetime | None = None) -> Path:
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    candidate = settings_path.with_name(f"{settings_path.name}.aftercode-bak-{stamp}")
    n = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = settings_path.with_name(f"{settings_path.name}.aftercode-bak-{stamp}-{n}")
        n += 1
    return candidate


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def verify_unchanged(plan: Plan) -> None:
    """Raise if the settings file differs from the text the diff was computed from."""
    if _read_text(plan.target_path) != plan.old_text:
        raise ConcurrentChangeError(
            f"{_tilde(plan.target_path)} changed after the diff was shown; nothing was written. "
            "Run the command again."
        )


def write_settings(plan: Plan) -> Path | None:
    """Back up the current file (if any) and write the new settings. Returns the backup path.

    The backup sits next to the path the user knows (``settings.json``), and holds
    the content of the real file.
    """
    verify_unchanged(plan)
    backup = None
    if plan.old_text is not None and plan.target_path.exists():
        backup = backup_path(plan.settings_path)
        shutil.copy2(plan.target_path, backup)
    _atomic_write(plan.target_path, plan.new_text)
    return backup


def copy_emitter() -> Path:
    """Copy the packaged emitter into place atomically.

    Hooks may start the emitter at any moment, so it is never rewritten in place:
    the new copy goes to a temporary file in the same directory and is renamed over it.
    """
    dest = paths.emit_path()
    paths.ensure_dir(dest.parent)
    tmp = dest.with_name(f".{dest.name}.tmp-{os.getpid()}")
    try:
        with as_file(files("aftercode").joinpath("emit", paths.EMIT_NAME)) as src:
            shutil.copyfile(src, tmp)
        tmp.chmod(0o755)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def run_install(confirm: Confirm, echo: Echo, settings_path: Path | None = None) -> int:
    try:
        plan = plan_install(settings_path)
    except hooks.SettingsError as exc:
        echo(f"error: {exc}")
        return 1
    if not plan.settings_change and not plan.emitter_needs_copy:
        paths.ensure_dir(paths.spool_dir())
        echo("aftercode is already installed; nothing to change.")
        return 0
    if plan.emitter_needs_copy:
        echo(f"Will copy the emitter to {_tilde(paths.emit_path())}")
    if plan.settings_change:
        echo(f"Will update {plan.describe_target()}:")
        echo(plan.diff() or "(formatting only)")
    if not confirm("Apply these changes?"):
        echo("Aborted; nothing changed.")
        return 1
    try:
        if plan.settings_change:
            verify_unchanged(plan)  # fail before touching anything else
        if plan.emitter_needs_copy:
            copy_emitter()
        paths.ensure_dir(paths.spool_dir())
        if plan.settings_change:
            backup = write_settings(plan)
            if backup:
                echo(f"Backup: {_tilde(backup)}")
    except ConcurrentChangeError as exc:
        echo(f"error: {exc}")
        return 1
    echo("Installed.")
    return 0


def run_uninstall(confirm: Confirm, echo: Echo, settings_path: Path | None = None) -> int:
    try:
        plan = plan_uninstall(settings_path)
    except hooks.SettingsError as exc:
        echo(f"error: {exc}")
        return 1
    if not plan.settings_change:
        echo("No aftercode hooks found; nothing to change.")
        return 0
    echo(f"Will update {plan.describe_target()}:")
    echo(plan.diff())
    if not confirm("Apply these changes?"):
        echo("Aborted; nothing changed.")
        return 1
    try:
        backup = write_settings(plan)
    except ConcurrentChangeError as exc:
        echo(f"error: {exc}")
        return 1
    if backup:
        echo(f"Backup: {_tilde(backup)}")
    echo("Uninstalled the aftercode hooks. Data in ~/.aftercode/ was left in place.")
    return 0
