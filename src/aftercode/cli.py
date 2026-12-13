"""Command-line entry point."""

from __future__ import annotations

import argparse
import sys

from . import __version__


def _confirm(question: str) -> bool:
    try:
        answer = input(f"{question} [y/N] ")
    except EOFError:
        print()
        return False
    return answer.strip().lower() in ("y", "yes")


def _echo(text: str) -> None:
    print(text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aftercode",
        description="Side-pane monitor for Claude Code: prompt reviews and short lessons.",
    )
    parser.add_argument("--version", action="version", version=f"aftercode {__version__}")
    sub = parser.add_subparsers(dest="command", description="Without a command, aftercode starts the monitor TUI.")
    sub.add_parser("install", help="register the aftercode hooks in ~/.claude/settings.json")
    sub.add_parser("uninstall", help="remove the aftercode hooks from ~/.claude/settings.json")
    sub.add_parser("doctor", help="check Claude Code, hooks, spool and auth (makes one evaluator call)")
    rp = sub.add_parser("replay", help="feed recorded hook events (*.json, name order) into the spool")
    rp.add_argument("dir", help="directory with hook event JSON files")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "install":
        from .install import run_install

        return run_install(_confirm, _echo)
    if args.command == "uninstall":
        from .install import run_uninstall

        return run_uninstall(_confirm, _echo)
    if args.command == "doctor":
        from .config import ConfigError, load_config
        from .doctor import run_doctor
        from .evaluator import ClaudeCliEvaluator

        try:
            cfg = load_config()
        except ConfigError as exc:
            print(f"error: config.toml: {exc}", file=sys.stderr)
            return 1
        evaluator = ClaudeCliEvaluator(auth=cfg.evaluator.auth, timeout_s=cfg.evaluator.timeout_s)
        return run_doctor(_echo, evaluator)
    if args.command == "replay":
        return _replay(args.dir)
    from .tui import run

    return run()


def _replay(directory: str) -> int:
    from pathlib import Path

    from .pidfile import live_monitor_pid
    from .spool import replay

    src = Path(directory)
    if not src.is_dir():
        print(f"error: {directory} is not a directory", file=sys.stderr)
        return 1
    if live_monitor_pid() is None:
        print("warning: no running monitor; it deletes leftover spool files when it starts.", file=sys.stderr)
    n = replay(src)
    print(f"Queued {n} events.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
