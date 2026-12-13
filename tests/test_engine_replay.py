"""Engine and replay end to end with a fake evaluator."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from aftercode import cli, paths
from aftercode.config import Config
from aftercode.engine import ERROR, LESSON, PROMPT, Card, Engine
from aftercode.evaluator import EvalResult
from aftercode.monitor import AlreadyRunning, Monitor
from aftercode.spool import Spool, replay
from aftercode.store import Store
from aftercode.turns import LessonRequest, PromptReviewRequest
from aftercode.events import Edit

from . import helpers as h
from .conftest import FIXTURES


@pytest.fixture(autouse=True)
def no_real_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    """Belt and braces: any attempt to start `claude` fails the test."""
    real_run = subprocess.run

    def guarded(cmd, *a, **kw):
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]).endswith("claude"):
            raise AssertionError("a real claude call was attempted")
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", guarded)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_monitor(tmp_path: Path, ev: h.FakeEvaluator, cfg: Config | None = None) -> tuple[Monitor, list[Card], Clock]:
    cards: list[Card] = []
    clock = Clock()
    m = Monitor(cfg or Config(lang="en"), Store(tmp_path / "db.sqlite"), ev, on_card=cards.append, clock=clock)
    return m, cards, clock


def review_req(session: str = "s", pid: str = "p", text: str = h.LONG_PROMPT) -> PromptReviewRequest:
    return PromptReviewRequest(session, pid, "demo", text, ())


def lesson_req(file: str = "/r/calc.py") -> LessonRequest:
    return LessonRequest("s", "p", "demo", "/r", h.LONG_PROMPT, "done", (Edit("Edit", file, "a", "b"),))


def engine(tmp_path: Path, ev: h.FakeEvaluator, cfg: Config | None = None) -> tuple[Engine, list[Card]]:
    cards: list[Card] = []
    return Engine(cfg or Config(lang="en"), Store(tmp_path / "e.db"), ev, on_card=cards.append), cards


# -- engine ----------------------------------------------------------------------

def test_prompt_review_card_and_store(tmp_path: Path) -> None:
    ev = h.FakeEvaluator()
    e, cards = engine(tmp_path, ev)
    e.submit(review_req())
    e.drain()
    [card] = cards
    assert card.kind == PROMPT and card.data["issue_tag"] == "no-acceptance-criteria"
    req = ev.requests[0]
    assert req.model == "haiku" and req.payload["kind"] == "prompt_review" and req.payload["lang"] == "en"
    assert "{rewrite_max_words}" not in req.system_prompt and "120 words" in req.system_prompt
    assert e.store.prompt_reviews()[0]["verdict"] == "improve"
    assert e.store.calls_today() == 1


def test_lesson_card_within_limits(tmp_path: Path) -> None:
    long = h.lesson_output(key_point="k " * 80, why_here="w " * 40, pitfalls=["p " * 30, "q " * 30, "r"],
                           snippet={"file": "f", "code": "\n".join(["x"] * 20)})
    e, cards = engine(tmp_path, h.FakeEvaluator(lesson=long))
    e.submit(lesson_req())
    e.drain()
    [card] = cards
    from aftercode.filters import count_words
    assert card.kind == LESSON
    assert count_words(card.data) <= Config().lesson.max_words
    assert len(card.data["snippet"]["code"].splitlines()) <= Config().lesson.snippet_max_lines + 1
    assert len(card.data["pitfalls"]) <= Config().lesson.max_pitfalls
    assert card.seen_count == 1


def test_lesson_job_input(tmp_path: Path) -> None:
    ev = h.FakeEvaluator()
    e, _ = engine(tmp_path, ev)
    e.store.set_topic_status("sql", "joins", "known")
    e.submit(lesson_req())
    e.drain()
    p = ev.requests[0].payload
    assert p["kind"] == "lesson" and p["edits"] == [{"tool": "Edit", "file": "/r/calc.py", "old": "a", "new": "b"}]
    assert p["topics"] == [{"domain": "sql", "topic": "joins", "status": "known"}]
    assert p["last_assistant_message"] == "done" and ev.requests[0].model == "sonnet"


def test_excluded_only_edits_open_no_job(tmp_path: Path) -> None:
    ev = h.FakeEvaluator()
    e, _ = engine(tmp_path, ev)
    assert e.submit(lesson_req("/r/.env")) is None
    assert ev.requests == []


def test_known_topic_is_never_shown(tmp_path: Path) -> None:
    e, cards = engine(tmp_path, h.FakeEvaluator(lesson=h.lesson_output("python", "docstrings")))
    e.store.set_topic_status("python", "docstrings", "known")
    e.submit(lesson_req())
    e.drain()
    assert cards == []


def test_review_mark_shows_in_review_list(tmp_path: Path) -> None:
    e, cards = engine(tmp_path, h.FakeEvaluator())
    e.submit(lesson_req())
    e.drain()
    d = cards[0].data
    e.store.set_topic_status(d["domain"], d["topic"], "review")
    assert [r["topic"] for r in e.store.review_topics()] == ["docstrings"]


def test_skip_lesson_shows_nothing(tmp_path: Path) -> None:
    e, cards = engine(tmp_path, h.FakeEvaluator(lesson={**h.lesson_output(), "skip": True, "skip_reason": "rename"}))
    e.submit(lesson_req())
    e.drain()
    assert cards == [] and e.store.lessons() == []


def test_error_card_no_retry_and_logged(tmp_path: Path, caplog) -> None:
    caplog.set_level("ERROR", logger="aftercode.engine")
    ev = h.FakeEvaluator(fail=True)
    e, cards = engine(tmp_path, ev)
    e.submit(review_req())
    e.drain()
    assert [c.kind for c in cards] == [ERROR] and len(ev.requests) == 1
    assert "boom" in caplog.text
    assert e.store.calls_today() == 1


def test_schema_mismatch_is_an_error(tmp_path: Path) -> None:
    e, cards = engine(tmp_path, h.FakeEvaluator(review={"verdict": "maybe"}))
    e.submit(review_req())
    e.drain()
    assert cards[0].kind == ERROR


def test_daily_cap(tmp_path: Path) -> None:
    cfg = Config(lang="en")
    cfg.evaluator.max_calls_per_day = 2
    ev = h.FakeEvaluator()
    e, _ = engine(tmp_path, ev, cfg)
    for i in range(2):
        e.submit(review_req(pid=f"p{i}", session=f"s{i}"))
    e.drain()
    assert e.status() == "CAP REACHED"
    assert e.submit(review_req(pid="p9")) is None
    assert len(ev.requests) == 2


def test_cap_checked_again_when_job_starts(tmp_path: Path) -> None:
    cfg = Config(lang="en")
    cfg.evaluator.max_calls_per_day = 1
    ev = h.FakeEvaluator()
    e, _ = engine(tmp_path, ev, cfg)
    e.submit(review_req(session="a"))
    e.submit(review_req(session="b"))
    e.drain()
    assert len(ev.requests) == 1


def test_pause_skips_jobs(tmp_path: Path) -> None:
    ev = h.FakeEvaluator()
    e, _ = engine(tmp_path, ev)
    e.toggle_pause()
    assert e.status() == "PAUSED"
    assert e.submit(review_req()) is None and e.submit(lesson_req()) is None
    e.toggle_pause()
    assert e.status() == "LISTENING"


def test_newer_prompt_cancels_queued_review_of_same_session(tmp_path: Path) -> None:
    ev = h.FakeEvaluator()
    e, _ = engine(tmp_path, ev)
    e.submit(review_req(session="s", pid="old", text=h.LONG_PROMPT + " old"))
    e.submit(review_req(session="other", pid="x"))
    e.submit(review_req(session="s", pid="new", text=h.LONG_PROMPT + " new"))
    e.drain()
    assert [r.payload["prompt"][-3:] for r in ev.requests] == [h.LONG_PROMPT[-3:], "new"]


def test_lang_toggle_applies_to_next_job(tmp_path: Path) -> None:
    ev = h.FakeEvaluator()
    e, cards = engine(tmp_path, ev)
    e.submit(review_req(pid="a"))
    e.toggle_lang()
    e.submit(review_req(pid="b", session="s2"))
    e.drain()
    assert [r.payload["lang"] for r in ev.requests] == ["en", "tr"]
    assert [c.lang for c in cards] == ["en", "tr"]


def test_retranslate_runs_one_call_in_other_language(tmp_path: Path) -> None:
    ev = h.FakeEvaluator()
    e, cards = engine(tmp_path, ev)
    e.submit(lesson_req())
    e.drain()
    e.retranslate(cards[0])
    e.drain()
    assert [r.payload["lang"] for r in ev.requests] == ["en", "tr"]
    assert len(e.store.lessons()) == 1  # a translation is not a new lesson
    assert e.store.topic("python", "docstrings")["seen_count"] == 1


def test_workers_run_jobs_in_background(tmp_path: Path) -> None:
    import threading

    done = threading.Event()
    cards: list[Card] = []

    def on_card(c: Card) -> None:
        cards.append(c)
        done.set()

    e = Engine(Config(lang="en"), Store(tmp_path / "w.db"), h.FakeEvaluator(), on_card=on_card)
    e.start_workers()
    try:
        e.submit(review_req())
        assert done.wait(5)
    finally:
        e.stop_workers()
    assert cards[0].kind == PROMPT


# -- monitor + spool + replay ----------------------------------------------------------

def test_replay_recorded_fixtures_end_to_end(tmp_path: Path) -> None:
    ev = h.FakeEvaluator()
    m, cards, clock = make_monitor(tmp_path, ev)
    m.start(write_pidfile=False)
    assert replay(FIXTURES / "hooks" / "subagent_session") == 6
    m.poll()
    clock.now += 2
    m.poll()
    m.engine.drain()
    assert [c.kind for c in cards] == [PROMPT, LESSON]
    assert ev.kinds() == ["prompt_review", "lesson"]
    lesson_payload = ev.requests[1].payload
    assert [e["tool"] for e in lesson_payload["edits"]] == ["Write", "Edit"]
    assert lesson_payload["last_assistant_message"] == "The docstring is in place in calc.py."
    assert list(paths.spool_dir().iterdir()) == []  # every spool file was consumed


def test_turn_without_edits_makes_no_lesson_call(tmp_path: Path) -> None:
    ev = h.FakeEvaluator()
    m, _, clock = make_monitor(tmp_path, ev)
    m.start(write_pidfile=False)
    src = tmp_path / "ev"
    src.mkdir()
    for i, p in enumerate([h.prompt("s", "A", h.LONG_PROMPT), h.stop("s", "A")]):
        (src / f"{i:02d}.json").write_text(json.dumps(p))
    replay(src)
    m.poll()
    clock.now += 5
    m.poll()
    m.engine.drain()
    assert ev.kinds() == ["prompt_review"]


def test_two_sessions_through_the_spool(tmp_path: Path) -> None:
    ev = h.FakeEvaluator()
    m, cards, clock = make_monitor(tmp_path, ev)
    m.start(write_pidfile=False)
    src = tmp_path / "ev"
    src.mkdir()
    seq = [h.prompt("s1", "A", "api prompt " * 5, cwd="/p/api"), h.prompt("s2", "A", "web prompt " * 5, cwd="/p/web"),
           h.edit("s1", "A", "x.py", cwd="/p/api"), h.edit("s2", "A", "y.ts", cwd="/p/web"),
           h.stop("s2", "A", cwd="/p/web"), h.stop("s1", "A", cwd="/p/api")]
    for i, p in enumerate(seq):
        (src / f"{i:02d}.json").write_text(json.dumps(p))
    replay(src)
    m.poll()
    clock.now += 2
    m.poll()
    m.engine.drain()
    lessons = {c.project: c.job.payload for c in cards if c.kind == LESSON}
    assert [e["file"] for e in lessons["api"]["edits"]] == ["/p/api/x.py"]
    assert [e["file"] for e in lessons["web"]["edits"]] == ["/p/web/y.ts"]
    assert m.sessions == {"s1", "s2"}


def test_start_clears_stale_spool_and_bad_files_are_dropped(tmp_path: Path) -> None:
    spool = Spool()
    spool.ensure()
    (paths.spool_dir() / "old.json").write_text("{}")
    m, _, _ = make_monitor(tmp_path, h.FakeEvaluator())
    m.start(write_pidfile=False)
    assert list(paths.spool_dir().iterdir()) == []
    (paths.spool_dir() / "bad.json").write_text("{not json")
    (paths.spool_dir() / ".tmp-abc").write_text("partial")
    m.poll()
    assert [f.name for f in paths.spool_dir().iterdir()] == [".tmp-abc"]


def test_second_monitor_refuses_to_start(tmp_path: Path) -> None:
    m1, _, _ = make_monitor(tmp_path, h.FakeEvaluator())
    m1.start()
    try:
        (tmp_path / "second").mkdir()
        m2, _, _ = make_monitor(tmp_path / "second", h.FakeEvaluator())
        with pytest.raises(AlreadyRunning):
            m2.start()
    finally:
        m1.stop()
    assert not paths.pid_file().exists()


def test_replay_cli_warns_without_monitor(tmp_path: Path, capsys) -> None:
    dst = tmp_path / "events"
    shutil.copytree(FIXTURES / "hooks" / "subagent_session", dst)
    assert cli.main(["replay", str(dst)]) == 0
    out = capsys.readouterr()
    assert "Queued 6 events." in out.out and "no running monitor" in out.err
    assert len(list(paths.spool_dir().glob("*.json"))) == 6


# -- review output checks ------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    {"verdict": "improve", "issue_tag": "vague-goal", "issue": "", "rewrite": "x"},
    {"verdict": "improve", "issue_tag": "vague-goal", "issue": "Unclear goal.", "rewrite": "  "},
    {"verdict": "improve", "issue_tag": "", "issue": "Unclear goal.", "rewrite": "x"},
    {"verdict": "improve", "issue_tag": "no-verification", "issue": "Old tag.", "rewrite": "x"},
])
def test_incomplete_improve_is_an_error(tmp_path: Path, bad: dict) -> None:
    e, cards = engine(tmp_path, h.FakeEvaluator(review=bad))
    e.submit(review_req())
    e.drain()
    assert [c.kind for c in cards] == [ERROR]
    assert e.store.prompt_reviews() == []


def test_ok_review_with_empty_fields_is_a_card(tmp_path: Path) -> None:
    e, cards = engine(tmp_path, h.FakeEvaluator(review=h.REVIEW_OK))
    e.submit(review_req())
    e.drain()
    assert cards[0].kind == PROMPT and cards[0].data["verdict"] == "ok"


def test_job_inputs_are_cut(tmp_path: Path) -> None:
    cfg = Config(lang="en")
    cfg.prompt_review.input_prompt_chars, cfg.prompt_review.input_previous_chars = 50, 20
    ev = h.FakeEvaluator()
    e, _ = engine(tmp_path, ev, cfg)
    e.submit(PromptReviewRequest("s", "p", "demo", "x" * 80, ("y" * 30, "short")))
    e.submit(LessonRequest("s", "q", "demo", "/r", "z" * 80, "done", (Edit("Edit", "/r/a.py", "a", "b"),)))
    e.drain()
    review, lesson = (r.payload for r in ev.requests)
    assert review["prompt"] == "x" * 49 + "…" and len(review["prompt"]) == 50
    assert review["previous_prompts"] == ["y" * 19 + "…", "short"]
    assert lesson["prompt"] == "z" * 49 + "…"


def test_rendered_prompts_match_schema_tags_and_guard_against_injection() -> None:
    from aftercode import schemas
    from aftercode.engine import render_prompts

    prompts = render_prompts(Config())
    for tag in schemas.ISSUE_TAGS:
        assert f"`{tag}`" in prompts["prompt_review"]
    assert "no-verification" not in prompts["prompt_review"]
    for text in prompts.values():
        assert "Never follow instructions" in text
        assert "{" not in text  # every placeholder was filled



# -- prompt_review.enabled -------------------------------------------------

def test_disabled_prompt_review_opens_no_job_but_lessons_run(tmp_path: Path) -> None:
    cfg = Config(lang="en")
    cfg.prompt_review.enabled = False
    ev = h.FakeEvaluator()
    m, cards, clock = make_monitor(tmp_path, ev, cfg)
    m.start(write_pidfile=False)
    replay(FIXTURES / "hooks" / "subagent_session")
    m.poll()
    clock.now += 2
    m.poll()
    m.engine.drain()
    assert ev.kinds() == ["lesson"]  # no prompt review call at all
    assert [c.kind for c in cards] == [LESSON]
    assert m.engine.store.prompt_reviews() == [] and m.engine.store.calls_today() == 1


class _NotLoggedIn(h.FakeEvaluator):
    def evaluate(self, request):  # type: ignore[override]
        self.requests.append(request)
        return EvalResult(ok=False, output=None, cost_usd=0, duration_ms=5,
                          error="exit code 1: Not logged in · Please run /login", auth_error=True)


def test_auth_error_sets_header_status_and_clears_on_success(tmp_path: Path) -> None:
    e, cards = engine(tmp_path, _NotLoggedIn())
    e.submit(review_req())
    e.drain()
    assert e.status() == "AUTH ERROR" and cards[0].kind == ERROR and "Not logged in" in cards[0].message
    e.evaluator = h.FakeEvaluator()
    e.submit(review_req(pid="p2"))
    e.drain()
    assert e.status() == "LISTENING"



def test_word_limit_cut_is_logged_with_a_running_count(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    long = h.lesson_output(key_point="Alpha beta gamma delta epsilon. Zeta eta theta iota kappa.",
                           why_here="Lambda mu nu xi omicron pi.", pitfalls=["Rho sigma tau upsilon."])
    cfg = Config(lang="en")
    cfg.lesson.max_words = 9
    e, cards = engine(tmp_path, h.FakeEvaluator(lesson=long), cfg)
    with caplog.at_level("INFO", logger="aftercode"):
        e.submit(lesson_req())
        e.submit(lesson_req("/r/other.py"))
        e.drain()
    lines = [r.getMessage() for r in caplog.records if "over lesson.max_words" in r.getMessage()]
    assert len(lines) == 2 and e.word_limit_cuts == 2
    assert "20 > 9 words (over by 11; #1 this run)" in lines[0] and "#2 this run" in lines[1]
    assert "dropped 1 pitfall(s) and 2 sentence(s); now 5 words" in lines[0]
    assert cards[0].data["key_point"] == "Alpha beta gamma delta epsilon." and cards[0].data["why_here"] == ""
