"""install / uninstall: hook block, backups, symlinks, idempotence."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from aftercode import hooks, install, paths

EMIT = "/Users/USER/.aftercode/bin/aftercode-emit"

USER_SETTINGS = {
    "model": "opus",
    "permissions": {"allow": ["Bash(ls *)"]},
    "hooks": {
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "~/bin/log-prompt"}]}],
        "PostToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "~/bin/audit", "timeout": 5}]},
        ],
        "Stop": [{"hooks": [{"type": "command", "command": "say done", "async": True}]}],
        "SessionStart": [{"hooks": [{"type": "command", "command": "~/bin/hello"}]}],
    },
}

EXPECTED_BLOCK = {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": EMIT, "async": True}]}],
    "PostToolUse": [
        {"matcher": "Edit|Write", "hooks": [{"type": "command", "command": EMIT, "async": True}]}
    ],
    "Stop": [{"hooks": [{"type": "command", "command": EMIT, "async": True}]}],
}


# --- pure merge / remove -------------------------------------------------------

def test_merge_into_empty_matches_spec_block() -> None:
    assert hooks.merge({}, EMIT) == {"hooks": EXPECTED_BLOCK}


def test_merge_is_idempotent() -> None:
    once = hooks.merge(USER_SETTINGS, EMIT)
    assert hooks.merge(once, EMIT) == once


def test_merge_keeps_other_hooks_and_keys_first_and_unchanged() -> None:
    merged = hooks.merge(USER_SETTINGS, EMIT)
    for key in ("model", "permissions"):
        assert merged[key] == USER_SETTINGS[key]
    for event, groups in USER_SETTINGS["hooks"].items():
        assert merged["hooks"][event][: len(groups)] == groups
    assert merged["hooks"]["SessionStart"] == USER_SETTINGS["hooks"]["SessionStart"]
    for event, block in EXPECTED_BLOCK.items():
        assert merged["hooks"][event][-1] == block[0]


def test_merge_does_not_mutate_input() -> None:
    original = copy.deepcopy(USER_SETTINGS)
    hooks.merge(USER_SETTINGS, EMIT)
    assert USER_SETTINGS == original


def test_merge_replaces_stale_aftercode_entry() -> None:
    stale = "/home/OLD/.aftercode/bin/aftercode-emit"
    merged = hooks.merge(hooks.merge(USER_SETTINGS, stale), EMIT)
    commands = [
        h["command"] for groups in merged["hooks"].values() for g in groups for h in g["hooks"]
        if hooks.is_aftercode_handler(h)
    ]
    assert commands == [EMIT, EMIT, EMIT]


def test_merge_keeps_existing_correct_entry_in_place() -> None:
    merged = hooks.merge(USER_SETTINGS, EMIT)
    # a hook the user adds after ours must keep its position on re-install
    merged["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "~/bin/late"}]})
    assert hooks.merge(merged, EMIT) == merged


def test_remove_restores_original_exactly() -> None:
    assert hooks.remove(hooks.merge(USER_SETTINGS, EMIT)) == USER_SETTINGS
    assert hooks.remove(hooks.merge({}, EMIT)) == {}
    assert hooks.remove(hooks.merge({"theme": "dark"}, EMIT)) == {"theme": "dark"}


def test_remove_is_idempotent_and_leaves_foreign_settings_alone() -> None:
    assert hooks.remove(USER_SETTINGS) == USER_SETTINGS
    once = hooks.remove(hooks.merge(USER_SETTINGS, EMIT))
    assert hooks.remove(once) == once


def test_remove_keeps_foreign_handler_in_shared_group() -> None:
    shared = {"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "say done"},
        {"type": "command", "command": EMIT, "async": True},
    ]}]}}
    assert hooks.remove(shared) == {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}


def test_remove_keeps_unrelated_empty_event_lists() -> None:
    s = {"hooks": {"Notification": []}}
    assert hooks.remove(hooks.merge(s, EMIT)) == s


def test_is_installed() -> None:
    assert not hooks.is_installed(USER_SETTINGS, EMIT)
    assert hooks.is_installed(hooks.merge(USER_SETTINGS, EMIT), EMIT)


@pytest.mark.parametrize("bad", [{"hooks": []}, {"hooks": {"Stop": {}}}])
def test_merge_refuses_unexpected_shapes(bad: dict) -> None:
    with pytest.raises(hooks.SettingsError):
        hooks.merge(bad, EMIT)


def test_command_is_shell_quoted_when_needed() -> None:
    assert hooks.emit_command("/Users/A B/.aftercode/bin/aftercode-emit") == "'/Users/A B/.aftercode/bin/aftercode-emit'"
    assert hooks.is_aftercode_handler(hooks.desired_handler("/Users/A B/.aftercode/bin/aftercode-emit"))


# --- install / uninstall on files (temp $HOME) ---------------------------------

class Recorder:
    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.questions: list[str] = []
        self.lines: list[str] = []

    def confirm(self, q: str) -> bool:
        self.questions.append(q)
        return self.answer

    def echo(self, s: str) -> None:
        self.lines.append(s)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def settings_file(home: Path, data: dict | None = None, text: str | None = None) -> Path:
    path = home / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if text is None:
        text = json.dumps(data, indent=2) + "\n"
    path.write_text(text)
    return path


def backups(home: Path) -> list[Path]:
    return sorted((home / ".claude").glob("settings.json.aftercode-bak-*"))


def test_install_writes_block_backup_and_emitter(home: Path) -> None:
    path = settings_file(home, USER_SETTINGS)
    original = path.read_text()
    rec = Recorder(True)
    assert install.run_install(rec.confirm, rec.echo) == 0

    emit = str(paths.emit_path())
    data = json.loads(path.read_text())
    assert data == hooks.merge(USER_SETTINGS, emit)
    assert "+" in rec.text and emit in rec.text  # the diff was shown
    assert len(rec.questions) == 1

    [bak] = backups(home)
    assert bak.read_text() == original

    dest = paths.emit_path()
    assert dest.read_bytes() == install.packaged_emitter_bytes()
    assert os.access(dest, os.X_OK)
    assert paths.spool_dir().is_dir()


def test_install_twice_changes_nothing(home: Path) -> None:
    path = settings_file(home, USER_SETTINGS)
    install.run_install(Recorder(True).confirm, Recorder(True).echo)
    after_first = path.read_text()
    rec = Recorder(True)
    assert install.run_install(rec.confirm, rec.echo) == 0
    assert rec.questions == []
    assert "already installed" in rec.text
    assert path.read_text() == after_first
    assert len(backups(home)) == 1


def test_install_declined_changes_nothing(home: Path) -> None:
    path = settings_file(home, USER_SETTINGS)
    original = path.read_text()
    rec = Recorder(False)
    assert install.run_install(rec.confirm, rec.echo) == 1
    assert path.read_text() == original
    assert backups(home) == []
    assert not paths.emit_path().exists()


def test_install_without_settings_file_creates_it(home: Path) -> None:
    rec = Recorder(True)
    assert install.run_install(rec.confirm, rec.echo) == 0
    data = json.loads(paths.claude_settings_path().read_text())
    assert data == hooks.merge({}, str(paths.emit_path()))
    assert backups(home) == []  # nothing existed to back up


def test_install_refuses_invalid_json(home: Path) -> None:
    path = settings_file(home, text="{ not json")
    rec = Recorder(True)
    assert install.run_install(rec.confirm, rec.echo) == 1
    assert path.read_text() == "{ not json"
    assert rec.questions == []
    assert "not valid JSON" in rec.text


def test_install_repairs_modified_emitter(home: Path) -> None:
    settings_file(home, USER_SETTINGS)
    install.run_install(Recorder(True).confirm, Recorder(True).echo)
    paths.emit_path().write_text("#!/bin/sh\necho tampered\n")
    rec = Recorder(True)
    assert install.run_install(rec.confirm, rec.echo) == 0
    assert paths.emit_path().read_bytes() == install.packaged_emitter_bytes()
    assert len(backups(home)) == 1  # settings untouched, no new backup


def test_emitter_is_replaced_by_rename_not_rewritten_in_place(home: Path) -> None:
    """A hook may be running the old emitter: the old file must stay intact, not be overwritten."""
    old = install.copy_emitter()
    old.write_text("#!/bin/sh\nexit 0\n")
    old_inode = old.stat().st_ino
    with old.open("rb") as running:  # stands in for a shell that has the old script open
        new = install.copy_emitter()
        assert running.read() == b"#!/bin/sh\nexit 0\n"  # the open file was not rewritten
    assert new.stat().st_ino != old_inode
    assert new.read_bytes() == install.packaged_emitter_bytes()
    assert new.stat().st_mode & 0o777 == 0o755
    assert [p.name for p in new.parent.iterdir()] == [new.name]  # no temp file left behind


def test_uninstall_restores_and_is_idempotent(home: Path) -> None:
    path = settings_file(home, USER_SETTINGS)
    install.run_install(Recorder(True).confirm, Recorder(True).echo)

    rec = Recorder(True)
    assert install.run_uninstall(rec.confirm, rec.echo) == 0
    assert json.loads(path.read_text()) == USER_SETTINGS
    assert len(backups(home)) == 2

    rec2 = Recorder(True)
    assert install.run_uninstall(rec2.confirm, rec2.echo) == 0
    assert rec2.questions == []
    assert json.loads(path.read_text()) == USER_SETTINGS
    assert len(backups(home)) == 2


def test_uninstall_without_settings_file(home: Path) -> None:
    rec = Recorder(True)
    assert install.run_uninstall(rec.confirm, rec.echo) == 0
    assert not paths.claude_settings_path().exists()


def test_uninstall_declined_changes_nothing(home: Path) -> None:
    path = settings_file(home, USER_SETTINGS)
    install.run_install(Recorder(True).confirm, Recorder(True).echo)
    installed = path.read_text()
    assert install.run_uninstall(Recorder(False).confirm, Recorder(False).echo) == 1
    assert path.read_text() == installed


def test_backup_names_do_not_collide(home: Path) -> None:
    from datetime import datetime

    path = settings_file(home, {})
    now = datetime(2026, 12, 12, 21, 0, 0)
    first = install.backup_path(path, now)
    first.write_text("x")
    second = install.backup_path(path, now)
    assert first.name == "settings.json.aftercode-bak-20261212-210000"
    assert second.name == "settings.json.aftercode-bak-20261212-210000-1"


# --- symlinked settings.json --------------------------------------------------

def symlinked_settings(home: Path, tmp_path: Path) -> tuple[Path, Path]:
    target = tmp_path / "dotfiles" / "claude-settings.json"
    target.parent.mkdir()
    target.write_text(json.dumps(USER_SETTINGS, indent=2) + "\n")
    target.chmod(0o640)
    link = home / ".claude" / "settings.json"
    link.parent.mkdir()
    link.symlink_to(target)
    return link, target


def test_install_through_symlink_keeps_link_and_edits_target(home: Path, tmp_path: Path) -> None:
    link, target = symlinked_settings(home, tmp_path)
    original = target.read_text()
    rec = Recorder(True)
    assert install.run_install(rec.confirm, rec.echo) == 0

    assert link.is_symlink()
    assert Path(os.readlink(link)) == target
    assert json.loads(target.read_text()) == hooks.merge(USER_SETTINGS, str(paths.emit_path()))
    assert os.stat(target).st_mode & 0o777 == 0o640  # mode kept
    # the diff names the real file
    assert f"--- {target} (current)" in rec.text
    assert f"symlink target of ~/.claude/settings.json" in rec.text
    # backup next to the link, holding the original content
    [bak] = backups(home)
    assert not bak.is_symlink() and bak.read_text() == original
    assert list(target.parent.iterdir()) == [target]  # no temp files left in the target dir


def test_uninstall_through_symlink_keeps_link(home: Path, tmp_path: Path) -> None:
    link, target = symlinked_settings(home, tmp_path)
    install.run_install(lambda q: True, lambda s: None)
    assert install.run_uninstall(lambda q: True, lambda s: None) == 0
    assert link.is_symlink()
    assert json.loads(target.read_text()) == USER_SETTINGS


# --- file changed between diff and write -------------------------------------

def test_install_aborts_if_settings_changed_after_diff(home: Path) -> None:
    path = settings_file(home, USER_SETTINGS)

    def confirm_while_someone_edits(q: str) -> bool:
        path.write_text(json.dumps({**USER_SETTINGS, "model": "sonnet"}, indent=2) + "\n")
        return True

    edited_lines: list[str] = []
    assert install.run_install(confirm_while_someone_edits, edited_lines.append) == 1
    assert json.loads(path.read_text())["model"] == "sonnet"  # the other edit survives
    assert "hooks" in json.loads(path.read_text()) and not hooks.is_installed(
        json.loads(path.read_text()), str(paths.emit_path())
    )
    assert backups(home) == []
    assert not paths.emit_path().exists()  # nothing else was touched either
    assert any("changed after the diff was shown" in line for line in edited_lines)


def test_install_aborts_if_settings_created_after_diff(home: Path) -> None:
    path = home / ".claude" / "settings.json"

    def confirm_while_someone_creates(q: str) -> bool:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
        return True

    assert install.run_install(confirm_while_someone_creates, lambda s: None) == 1
    assert path.read_text() == "{}\n"


def test_uninstall_aborts_if_settings_changed_after_diff(home: Path) -> None:
    path = settings_file(home, USER_SETTINGS)
    install.run_install(lambda q: True, lambda s: None)
    installed = path.read_text()

    def confirm_while_someone_edits(q: str) -> bool:
        path.write_text(installed.replace('"opus"', '"haiku"'))
        return True

    assert install.run_uninstall(confirm_while_someone_edits, lambda s: None) == 1
    assert path.read_text() == installed.replace('"opus"', '"haiku"')
    assert len(backups(home)) == 1  # only the install backup


def test_merge_upgrades_old_notebookedit_matcher() -> None:
    old = {"hooks": {"PostToolUse": [{"matcher": "Edit|Write|NotebookEdit",
                                      "hooks": [{"type": "command", "command": EMIT, "async": True}]}]}}
    merged = hooks.merge(old, EMIT)
    assert merged["hooks"]["PostToolUse"] == EXPECTED_BLOCK["PostToolUse"]
