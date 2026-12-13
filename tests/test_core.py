"""Config, filters, schemas and store."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from aftercode import filters, schemas
from aftercode.config import Config, ConfigError, LessonConfig, load_config
from aftercode.events import Edit
from aftercode.store import Store

from . import helpers as h

# -- config ----------------------------------------------------------------------


def test_defaults_match_spec(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "missing.toml", env={"LANG": "en_US.UTF-8"})
    assert cfg.lang == "en"
    assert (cfg.evaluator.auth, cfg.evaluator.timeout_s, cfg.evaluator.max_parallel,
            cfg.evaluator.max_calls_per_day) == ("plan", 60, 1, 200)
    assert (cfg.models.prompt_review, cfg.models.lesson) == ("haiku", "sonnet")
    assert (cfg.prompt_review.min_chars, cfg.prompt_review.context_prompts, cfg.prompt_review.rewrite_max_words) == (40, 3, 120)
    assert (cfg.prompt_review.input_prompt_chars, cfg.prompt_review.input_previous_chars) == (4000, 1000)
    assert cfg.prompt_review.enabled is True
    assert (cfg.lesson.max_words, cfg.lesson.snippet_max_lines, cfg.lesson.max_pitfalls, cfg.lesson.topics_limit) == (90, 8, 2, 200)
    assert cfg.capture.max_chars_per_file == 6000 and cfg.capture.max_chars_total == 24000
    assert (cfg.spool.poll_ms, cfg.spool.stop_settle_ms, cfg.spool.deferred_timeout_s) == (300, 1500, 600)
    assert (cfg.store.retention_days, cfg.store.max_prompt_chars) == (0, 2000)


def test_lang_follows_LANG_when_unset(tmp_path: Path) -> None:
    assert load_config(tmp_path / "x.toml", env={"LANG": "tr_TR.UTF-8"}).lang == "tr"
    assert load_config(tmp_path / "x.toml", env={}).lang == "en"


def test_file_overrides(tmp_path: Path) -> None:
    f = tmp_path / "config.toml"
    f.write_text('lang = "en"\n[evaluator]\nmax_parallel = 2\ntimeout_s = 30\n[capture]\nexclude_globs = ["*.sql"]\n')
    cfg = load_config(f, env={"LANG": "tr_TR"})
    assert cfg.lang == "en" and cfg.evaluator.max_parallel == 2 and cfg.evaluator.timeout_s == 30.0
    assert cfg.capture.exclude_globs == ["*.sql"]
    assert cfg.models.lesson == "sonnet"


def test_prompt_review_enabled_is_a_bool(tmp_path: Path) -> None:
    f = tmp_path / "config.toml"
    f.write_text("[prompt_review]\nenabled = false\n")
    assert load_config(f, env={}).prompt_review.enabled is False
    f.write_text('[prompt_review]\nenabled = "no"\n')
    with pytest.raises(ConfigError):
        load_config(f, env={})


@pytest.mark.parametrize("text", [
    'lang = "de"', "[evaluator]\nauth = \"token\"", "[evaluator]\nmax_parallel = 0",
    "[lesson]\nmax_words = \"many\"", "[nope]\nx = 1", "[spool]\npoll_ms = -1", "lang = ",
])
def test_invalid_config_is_rejected(tmp_path: Path, text: str) -> None:
    f = tmp_path / "config.toml"
    f.write_text(text + "\n")
    with pytest.raises(ConfigError):
        load_config(f)


# -- prompt skip rules ----------------------------------------------------------

@pytest.mark.parametrize("text,skipped", [
    ("/review the diff please and fix everything you find", True),
    ("fix it", True),
    ("<task-notification>\n<task-id>x</task-id>\n</task-notification>" + " " * 50, True),
    (h.LONG_PROMPT, False),
])
def test_prompt_skip_rules(text: str, skipped: bool) -> None:
    assert (filters.prompt_skip_reason(text, Config().prompt_review) is not None) is skipped


# -- edit filters -------------------------------------------------------------

@pytest.mark.parametrize("file,excluded", [
    ("/r/.env", True), ("/r/.env.local", True), ("/r/certs/server.pem", True), ("/r/uv.lock", True),
    ("/r/node_modules/x/index.js", True), ("/r/web/node_modules/a.js", True), ("/r/dist/app.js", True),
    ("/r/static/app.min.js", True), ("/r/src/app.py", False), ("/r/docs/distribution.md", False),
])
def test_exclude_globs(file: str, excluded: bool) -> None:
    assert filters.is_excluded(file, "/r", Config().capture.exclude_globs) is excluded


def test_truncation_per_file_and_total() -> None:
    cfg = Config().capture
    cfg.max_chars_per_file, cfg.max_chars_total = 10, 15
    edits = [Edit("Write", "/r/a.py", content="a" * 8), Edit("Edit", "/r/a.py", old="bbbb", new="cccc"),
             Edit("Write", "/r/b.py", content="d" * 20), Edit("Write", "/r/c.py", content="e")]
    out = filters.filter_edits(edits, "/r", cfg)
    assert out[0].content == "a" * 8
    assert (out[1].old, out[1].new) == ("bb", "")  # a.py capped at 10 chars
    assert out[2].content == "d" * 5  # total capped at 15
    assert len(out) == 3  # nothing left for c.py


def test_all_edits_excluded_gives_nothing() -> None:
    assert filters.filter_edits([Edit("Write", "/r/.env", content="K=V")], "/r", Config().capture) == []


# -- card limits ----------------------------------------------------------------

def test_lesson_limits_are_enforced() -> None:
    cfg = LessonConfig(max_words=20, snippet_max_lines=3, max_pitfalls=2)
    raw = h.lesson_output(
        key_point="word " * 15, why_here="why " * 10,
        snippet={"file": "f.py", "code": "\n".join(f"line{i}" for i in range(10))},
        pitfalls=["p one", "p two", "p three"],
    )
    out = filters.enforce_lesson_limits(raw, cfg)
    assert filters.count_words(out) <= cfg.max_words
    assert out["snippet"]["code"].splitlines() == ["line0", "line1", "line2", "…"]
    assert out["pitfalls"] == [] and out["why_here"] == "" and out["key_point"] == raw["key_point"].strip()


def test_word_limit_drops_trailing_pitfalls_first() -> None:
    raw = h.lesson_output(key_point="One two three four five. Six seven eight nine ten.",
                          why_here="It needed eight words to say this here.",
                          pitfalls=["First pitfall has six words here.", "Second pitfall has six words too."])
    out, cut = filters.limit_lesson(raw, LessonConfig(max_words=26))
    assert out["pitfalls"] == ["First pitfall has six words here."]
    assert (out["key_point"], out["why_here"]) == (raw["key_point"], raw["why_here"])
    assert cut is not None and (cut.words_before, cut.words_after, cut.dropped_pitfalls, cut.dropped_sentences) == (30, 24, 1, 0)


def test_word_limit_cuts_at_sentence_end_never_mid_sentence() -> None:
    raw = h.lesson_output(key_point="Alpha beta gamma delta epsilon. Zeta eta theta iota kappa.",
                          why_here="Lambda mu nu xi omicron pi.", pitfalls=["Rho sigma tau upsilon."])
    out, cut = filters.limit_lesson(raw, LessonConfig(max_words=9))
    assert out["key_point"] == "Alpha beta gamma delta epsilon."
    assert out["why_here"] == "" and out["pitfalls"] == []
    assert "…" not in out["key_point"]
    assert cut is not None and (cut.dropped_pitfalls, cut.dropped_sentences, cut.words_after) == (1, 2, 5)
    assert not cut.still_over


def test_word_limit_keeps_the_first_sentence_even_if_over() -> None:
    raw = h.lesson_output(key_point="This single sentence is far longer than the tiny limit allows.",
                          why_here="Second.", pitfalls=[])
    out, cut = filters.limit_lesson(raw, LessonConfig(max_words=5))
    assert out["key_point"] == raw["key_point"] and out["why_here"] == ""
    assert cut is not None and cut.still_over


def test_split_sentences() -> None:
    assert filters.split_sentences("Use `csv.DictReader` here. Then sum! Why? Done…  Next") == [
        "Use `csv.DictReader` here.", "Then sum!", "Why?", "Done…", "Next"]


def test_short_lesson_is_unchanged() -> None:
    raw = h.lesson_output()
    assert filters.limit_lesson(raw, LessonConfig()) == (raw, None)


# -- schemas -------------------------------------------------------------------------

def test_lesson_schema_limits_pitfalls() -> None:
    assert schemas.lesson_schema(LessonConfig(max_pitfalls=3))["properties"]["pitfalls"]["maxItems"] == 3


def test_output_validation() -> None:
    assert schemas.valid_prompt_review(h.REVIEW_OK) and schemas.valid_prompt_review(h.REVIEW_IMPROVE)
    assert not schemas.valid_prompt_review({**h.REVIEW_OK, "verdict": "meh"})
    assert schemas.valid_lesson(h.lesson_output())
    assert schemas.valid_lesson({"skip": True})
    assert not schemas.valid_lesson({**h.lesson_output(), "topic": ""})


# -- store ----------------------------------------------------------------------

@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "t.db")


def add(store: Store, domain: str = "sql", topic: str = "window-functions") -> int:
    return store.add_lesson(session_id="s", prompt_id="p", project="demo", lang="en", model="sonnet",
                            lesson=h.lesson_output(domain=domain, topic=topic))[1]


def test_lesson_counts_topic(store: Store) -> None:
    assert add(store) == 1 and add(store) == 2
    t = store.topic("sql", "window-functions")
    assert t["status"] == "new" and t["seen_count"] == 2


def test_topic_marks_and_review_list(store: Store) -> None:
    add(store, "sql", "joins")
    add(store, "sql", "cte")
    add(store, "sql", "cte")
    store.set_topic_status("sql", "joins", "review")
    store.set_topic_status("sql", "cte", "review")
    assert [r["topic"] for r in store.review_topics()] == ["cte", "joins"]  # seen_count desc
    store.set_topic_status("sql", "cte", "known")
    assert [r["topic"] for r in store.review_topics()] == ["joins"]
    with pytest.raises(ValueError):
        store.set_topic_status("sql", "cte", "maybe")


def test_topics_for_job_newest_first_and_limited(store: Store) -> None:
    for t in ("a", "b", "c"):
        add(store, "x", t)
    assert [r["topic"] for r in store.topics_for_job(2)] == ["c", "b"]
    assert set(store.topics_for_job(5)[0]) == {"domain", "topic", "status"}


def test_prompt_text_is_cut(store: Store) -> None:
    store.add_prompt_review(session_id="s", prompt_id="p", project="d", prompt_text="x" * 50,
                            review=h.REVIEW_IMPROVE, lang="en", model="haiku", max_prompt_chars=10)
    assert store.prompt_reviews()[0]["prompt_text"] == "x" * 10
    assert store.issue_tag_counts() == [{"issue_tag": "no-acceptance-criteria", "n": 1}]


def test_calls_today(store: Store) -> None:
    store.add_call(kind="lesson", model="sonnet", ok=True, cost_usd=0.01, duration_ms=10)
    assert store.calls_today() == 1
    assert store.calls_today(date.today() + timedelta(days=1)) == 0


def test_no_raw_payload_columns(store: Store) -> None:
    cols = {r["name"] for r in store._all("SELECT name FROM pragma_table_info('lessons')")}
    assert "last_assistant_message" not in cols and not any("diff" in c for c in cols)
