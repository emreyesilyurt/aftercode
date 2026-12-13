"""TUI with Textual's test API. Fake evaluator, no real calls."""

from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

import pytest

from textual.widgets import DataTable, ListView, Static, TabbedContent

from aftercode.config import Config
from aftercode.engine import LESSON, PROMPT
from aftercode.monitor import Monitor
from aftercode.spool import replay
from aftercode.store import Store
from aftercode.tui.app import AftercodeApp, CardItem

from . import helpers as h
from .conftest import FIXTURES
from .screen import svg_to_text


@pytest.fixture(autouse=True)
def no_system_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never touch the real clipboard: pbcopy is off unless a test installs a fake one."""
    monkeypatch.setattr("aftercode.tui.clipboard.find_pbcopy", lambda: None)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_app(tmp_path: Path, ev: h.FakeEvaluator | None = None,
             cfg: Config | None = None) -> tuple[AftercodeApp, Monitor, Clock, h.FakeEvaluator]:
    ev = ev or h.FakeEvaluator()
    clock = Clock()
    monitor = Monitor(cfg or Config(lang="en"), Store(tmp_path / "tui.db"), ev, clock=clock)
    monitor.start(write_pidfile=False)
    return AftercodeApp(monitor, start_workers=False), monitor, clock, ev


async def feed_fixture(app: AftercodeApp, monitor: Monitor, clock: Clock, pilot) -> None:
    replay(FIXTURES / "hooks" / "subagent_session")
    app.poll()
    clock.now += 2
    app.poll()
    monitor.engine.drain()
    await pilot.pause()


def header(app: AftercodeApp) -> str:
    return str(app.query_one("#header", Static).render())


def test_replay_event_produces_cards_in_live_tab(tmp_path: Path) -> None:
    async def run() -> None:
        app, monitor, clock, ev = make_app(tmp_path)
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            items = list(app.query_one("#cards", ListView).query(CardItem))
            assert [i.card.kind for i in items] == [LESSON, PROMPT]  # newest first
            assert app.query_one(TabbedContent).active == "live"
            assert "1 session" in header(app) and "2/200 calls" in header(app)
            svg = app.export_screenshot()
            assert "LESSON" in svg and "KEY" in svg and "WATCH" in svg
    asyncio.run(run())


def test_tab_keys(tmp_path: Path) -> None:
    async def run() -> None:
        app, *_ = make_app(tmp_path)
        async with app.run_test() as pilot:
            for key, tab in (("2", "lessons"), ("3", "review"), ("1", "live")):
                await pilot.press(key)
                assert app.query_one(TabbedContent).active == tab
    asyncio.run(run())


def test_lang_toggle_changes_next_job_only_and_labels_stay_english(tmp_path: Path) -> None:
    async def run() -> None:
        app, monitor, clock, ev = make_app(tmp_path)
        async with app.run_test(size=(60, 40)) as pilot:
            await pilot.press("l")
            assert "TR" in header(app)
            await feed_fixture(app, monitor, clock, pilot)
            assert {r.payload["lang"] for r in ev.requests} == {"tr"}
            svg = app.export_screenshot()
            for label in ("LESSON", "PROMPT", "KEY", "WHY", "SNIPPET", "Live", "Lessons", "Review"):
                assert label in svg
            await pilot.press("l")
            assert "EN" in header(app)
    asyncio.run(run())


def test_k_marks_known_and_f_shows_in_review_tab(tmp_path: Path) -> None:
    async def run() -> None:
        app, monitor, clock, ev = make_app(tmp_path)
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            assert app.selected_card().kind == LESSON
            await pilot.press("f")
            await pilot.press("3")
            table = app.query_one("#review-topics", DataTable)
            assert table.row_count == 1 and table.get_row_at(0)[:2] == ["python", "docstrings"]
            await pilot.press("1")
            await pilot.press("k")
            assert monitor.engine.store.topic("python", "docstrings")["status"] == "known"
            await pilot.press("3")
            assert app.query_one("#review-topics", DataTable).row_count == 0
            # a later lesson on the known topic is not shown
            before = len(list(app.query(CardItem)))
            monitor.engine.submit(h_lesson_request())
            monitor.engine.drain()
            await pilot.pause()
            assert len(list(app.query(CardItem))) == before
    asyncio.run(run())


def h_lesson_request():
    from aftercode.events import Edit
    from aftercode.turns import LessonRequest

    return LessonRequest("s", "x", "demo", "/r", h.LONG_PROMPT, "done", (Edit("Edit", "/r/a.py", "a", "b"),))


def test_lessons_tab_lists_and_marks_from_list(tmp_path: Path) -> None:
    async def run() -> None:
        app, monitor, clock, _ = make_app(tmp_path)
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            await pilot.press("2")
            assert len(app.query_one("#lesson-list", ListView)) == 1
            assert "python / docstrings" in svg_to_text(app.export_screenshot())
            await pilot.press("f")
            assert monitor.engine.store.topic("python", "docstrings")["status"] == "review"
    asyncio.run(run())


def test_pause_translate_and_copy(tmp_path: Path) -> None:
    async def run() -> None:
        app, monitor, clock, ev = make_app(tmp_path)
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            await pilot.press("down")  # select the PROMPT card
            assert app.selected_card().kind == PROMPT
            await pilot.press("c")
            assert app.clipboard == h.REVIEW_IMPROVE["rewrite"] and app.last_copy_method == "osc52"
            await pilot.press("t")
            monitor.engine.drain()
            await pilot.pause()
            assert ev.requests[-1].payload["lang"] == "tr" and ev.requests[-1].kind == "prompt_review"
            await pilot.press("p")
            assert "PAUSED" in header(app)
            await pilot.press("p")
            assert "LISTENING" in header(app)
    asyncio.run(run())


def test_error_card(tmp_path: Path) -> None:
    async def run() -> None:
        app, monitor, clock, _ = make_app(tmp_path, h.FakeEvaluator(fail=True))
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            kinds = [i.card.kind for i in app.query(CardItem)]
            assert kinds == ["ERROR", "ERROR"]
            assert "aftercode.log" in app.export_screenshot()
    asyncio.run(run())


def test_key_hints_render_literally(tmp_path: Path) -> None:
    async def run() -> None:
        app, monitor, clock, _ = make_app(tmp_path)
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            text = svg_to_text(app.export_screenshot())
            assert "[f] review" in text and "[k] known" in text and "[c] copy" in text
    asyncio.run(run())


def test_fits_60_columns(tmp_path: Path) -> None:
    """Minimum width: header and card titles are not cut at 60 columns."""
    async def run() -> None:
        app, monitor, clock, _ = make_app(tmp_path)
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            text = svg_to_text(app.export_screenshot())
            assert "2/200 calls · plan" in text
            assert "LESSON · demo-app · python / docstrings · 1×" in text
    asyncio.run(run())


def test_frame_follows_the_highlighted_card(tmp_path: Path) -> None:
    async def run() -> None:
        app, monitor, clock, _ = make_app(tmp_path)
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            await pilot.pause()
            items = list(app.query(CardItem))
            assert [i.selected for i in items] == [True, False]  # the new LESSON card, not the old PROMPT
            await pilot.press("down")
            await pilot.pause()
            assert [i.selected for i in app.query(CardItem)] == [False, True]
    asyncio.run(run())


def fake_pbcopy(tmp_path: Path, exit_code: int = 0) -> tuple[Path, Path]:
    out = tmp_path / "pbcopy.out"
    exe = tmp_path / "pbcopy"
    exe.write_text(f'#!/bin/sh\nprintf "%s" "$LANG" > "{out}.lang"\ncat > "{out}"\nexit {exit_code}\n')
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe, out


def copy_rewrite(tmp_path: Path, review: dict) -> AftercodeApp:
    async def run() -> AftercodeApp:
        app, monitor, clock, _ = make_app(tmp_path, h.FakeEvaluator(review=review))
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            await pilot.press("down")
            await pilot.press("c")
        return app
    return asyncio.run(run())


def test_copy_uses_pbcopy_when_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe, out = fake_pbcopy(tmp_path)
    monkeypatch.setattr("aftercode.tui.clipboard.find_pbcopy", lambda: str(exe))
    review = dict(h.REVIEW_IMPROVE, rewrite="Düzelt: <test adı> geçsin. ✓")
    app = copy_rewrite(tmp_path, review)
    assert app.last_copy_method == "pbcopy"
    assert out.read_bytes() == review["rewrite"].encode("utf-8")
    assert Path(f"{out}.lang").read_text() == "en_US.UTF-8"
    assert app.clipboard == ""  # no OSC 52 write when pbcopy worked


def test_copy_falls_back_to_osc52_when_pbcopy_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe, _ = fake_pbcopy(tmp_path, exit_code=1)
    monkeypatch.setattr("aftercode.tui.clipboard.find_pbcopy", lambda: str(exe))
    app = copy_rewrite(tmp_path, h.REVIEW_IMPROVE)
    assert app.last_copy_method == "osc52" and app.clipboard == h.REVIEW_IMPROVE["rewrite"]


def test_find_pbcopy_only_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    from aftercode.tui import clipboard

    monkeypatch.undo()  # drop the autouse stub; test the real lookup
    monkeypatch.setattr(clipboard.sys, "platform", "linux")
    assert clipboard.find_pbcopy() is None


def test_footer_at_60_columns_shows_action_keys_not_tab_keys(tmp_path: Path) -> None:
    async def run() -> None:
        app, *_ = make_app(tmp_path)
        async with app.run_test(size=(60, 24)) as pilot:
            await pilot.pause()
            footer = svg_to_text(app.export_screenshot()).splitlines()[-1]
            for hint in ("f Review", "k Known", "c Copy", "l Lang", "p Pause", "q Quit"):
                assert hint in footer, footer
            for hidden in ("1 Live", "2 Lessons", "3 Review"):
                assert hidden not in footer
            await pilot.press("2")  # hidden bindings still work
            assert app.query_one(TabbedContent).active == "lessons"
    asyncio.run(run())



def test_disabled_prompt_review_hides_prompt_cards_and_issue_table(tmp_path: Path) -> None:
    async def run(enabled: bool) -> tuple[list[str], str]:
        cfg = Config(lang="en")
        cfg.prompt_review.enabled = enabled
        app, monitor, clock, _ = make_app(tmp_path / str(enabled), cfg=cfg)
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            kinds = [i.card.kind for i in app.query(CardItem)]
            await pilot.press("3")
            await pilot.pause()
            return kinds, svg_to_text(app.export_screenshot())

    (tmp_path / "True").mkdir()
    (tmp_path / "False").mkdir()
    kinds, review = asyncio.run(run(False))
    assert kinds == [LESSON]
    assert "Topics to review" in review and "Prompt issues" not in review and "issue tag" not in review
    kinds, review = asyncio.run(run(True))  # control: the default still shows both
    assert kinds == [LESSON, PROMPT] and "Prompt issues" in review


# -- 60-column display fixes -------------------------------------------------

def lesson_title(tmp_path: Path, topic: str, width: int) -> str:
    async def run() -> str:
        d = tmp_path / f"{topic}-{width}"
        d.mkdir()
        app, monitor, clock, _ = make_app(d, h.FakeEvaluator(lesson=h.lesson_output("python", topic)))
        async with app.run_test(size=(width, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            return next(line for line in svg_to_text(app.export_screenshot()).splitlines() if "LESSON" in line)
    return asyncio.run(run())


def test_long_topic_title_drops_project_then_domain_but_keeps_topic_and_count(tmp_path: Path) -> None:
    topic = "type-hints-generic-containers"
    assert "LESSON · demo-app · python / type-hints-generic-containers · 1×" in lesson_title(tmp_path, topic, 100)
    narrow = lesson_title(tmp_path, topic, 60)
    assert "LESSON · python / type-hints-generic-containers · 1×" in narrow and "demo-app" not in narrow
    longer = "type-hints-for-generic-container-types"  # does not fit with the domain at 60 columns
    narrow = lesson_title(tmp_path, longer, 60)
    assert f"LESSON · {longer} · 1×" in narrow and "python" not in narrow


def test_fit_title_panel_picks_the_first_title_that_fits() -> None:
    from aftercode.tui.cards import TITLE_MARGIN, FitTitlePanel

    panel = FitTitlePanel(["x" * 30, "x" * 20, "x" * 10], "bold")
    assert panel.title_for(30 + TITLE_MARGIN) == "x" * 30
    assert panel.title_for(29 + TITLE_MARGIN) == "x" * 20
    assert panel.title_for(5 + TITLE_MARGIN) == "x" * 10  # nothing fits: the shortest, cut by Rich


def test_empty_why_here_row_is_hidden(tmp_path: Path) -> None:
    async def run() -> str:
        app, monitor, clock, _ = make_app(tmp_path, h.FakeEvaluator(lesson=h.lesson_output(why_here="")))
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            return svg_to_text(app.export_screenshot())
    text = asyncio.run(run())
    assert "KEY POINT" in text and "WHY HERE" not in text


def test_review_tab_fits_60_columns_without_horizontal_scroll(tmp_path: Path) -> None:
    async def run() -> None:
        lesson = h.lesson_output("algorithms", "sliding-window-rolling-sum")
        app, monitor, clock, _ = make_app(tmp_path, h.FakeEvaluator(lesson=lesson))
        async with app.run_test(size=(60, 40)) as pilot:
            await feed_fixture(app, monitor, clock, pilot)
            await pilot.press("f", "3")
            await pilot.pause()
            table = app.query_one("#review-topics", DataTable)
            last_seen = table.get_row_at(0)[3]
            assert len(last_seen) == 10 and last_seen.count("-") == 2  # YYYY-MM-DD
            assert table.max_scroll_x == 0
            assert last_seen in svg_to_text(app.export_screenshot())
    asyncio.run(run())
