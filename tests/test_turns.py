"""Turn grouping, including deferred background-subagent turns and parallel sessions."""

from __future__ import annotations

from aftercode.events import parse_event
from aftercode.turns import LessonRequest, PromptReviewRequest, TurnTracker

from . import helpers as h

SETTLE = 1.5
TIMEOUT = 600.0


class Driver:
    def __init__(self) -> None:
        self.t = TurnTracker(SETTLE, TIMEOUT, context_prompts=3)
        self.now = 0.0
        self.out: list = []

    def send(self, *payloads: dict, dt: float = 0.1) -> "Driver":
        for p in payloads:
            self.now += dt
            self.out += self.t.handle(parse_event(p), self.now)
            self.out += self.t.tick(self.now)
        return self

    def wait(self, seconds: float) -> "Driver":
        self.now += seconds
        self.out += self.t.tick(self.now)
        return self

    def lessons(self) -> list[LessonRequest]:
        return [r for r in self.out if isinstance(r, LessonRequest)]

    def reviews(self) -> list[PromptReviewRequest]:
        return [r for r in self.out if isinstance(r, PromptReviewRequest)]


def files(lesson: LessonRequest) -> list[str]:
    return [e.file.rsplit("/", 1)[-1] for e in lesson.edits]


# -- basics ------------------------------------------------------------------

def test_edit_turn_opens_one_lesson_after_settle() -> None:
    d = Driver().send(h.prompt("s", "A", h.LONG_PROMPT), h.edit("s", "A"), h.write("s", "A", "b.py"),
                      h.stop("s", "A", "all done"))
    assert d.lessons() == []  # still settling
    d.wait(SETTLE)
    [lesson] = d.lessons()
    assert lesson.prompt == h.LONG_PROMPT and lesson.last_assistant_message == "all done"
    assert files(lesson) == ["calc.py", "b.py"]
    assert lesson.project == "demo-app"


def test_turn_without_edits_opens_no_lesson() -> None:
    d = Driver().send(h.prompt("s", "A", h.LONG_PROMPT), h.stop("s", "A")).wait(SETTLE)
    assert d.lessons() == []
    assert len(d.reviews()) == 1


def test_edit_arriving_within_settle_window_is_included() -> None:
    d = Driver().send(h.prompt("s", "A", h.LONG_PROMPT), h.stop("s", "A"))
    d.send(h.edit("s", "A"), dt=0.5).wait(SETTLE)
    [lesson] = d.lessons()
    assert len(lesson.edits) == 1


def test_second_stop_opens_job_only_with_new_edits() -> None:
    d = Driver().send(h.prompt("s", "A", h.LONG_PROMPT), h.edit("s", "A"), h.stop("s", "A")).wait(SETTLE)
    d.send(h.stop("s", "A")).wait(SETTLE)
    assert len(d.lessons()) == 1
    d.send(h.edit("s", "A", "other.py"), h.stop("s", "A")).wait(SETTLE)
    assert len(d.lessons()) == 2
    assert files(d.lessons()[1]) == ["other.py"]


def test_interrupted_turn_edits_are_dropped_on_next_prompt() -> None:
    d = Driver().send(h.prompt("s", "A", h.LONG_PROMPT), h.edit("s", "A"))  # Esc: no Stop
    d.send(h.prompt("s", "B", h.LONG_PROMPT), h.edit("s", "B", "b.py"), h.stop("s", "B")).wait(SETTLE)
    [lesson] = d.lessons()
    assert lesson.prompt_id == "B" and files(lesson) == ["b.py"]


def test_previous_prompts_context() -> None:
    d = Driver()
    for i in range(5):
        d.send(h.prompt("s", f"P{i}", f"prompt {i} " * 10))
    assert d.reviews()[-1].previous_prompts == tuple(f"prompt {i} " * 10 for i in (1, 2, 3))


def test_parallel_sessions_do_not_mix() -> None:
    d = Driver().send(
        h.prompt("s1", "A", "first session prompt " * 3, cwd="/p/api"),
        h.prompt("s2", "A", "second session prompt " * 3, cwd="/p/web"),  # same prompt_id on purpose
        h.edit("s1", "A", "x.py", cwd="/p/api"),
        h.edit("s2", "A", "y.ts", cwd="/p/web"),
        h.stop("s2", "A", "web done", cwd="/p/web"),
        h.edit("s1", "A", "z.py", cwd="/p/api"),
        h.stop("s1", "A", "api done", cwd="/p/api"),
    ).wait(SETTLE)
    by_session = {l.session_id: l for l in d.lessons()}
    assert files(by_session["s1"]) == ["x.py", "z.py"] and by_session["s1"].project == "api"
    assert files(by_session["s2"]) == ["y.ts"] and by_session["s2"].last_assistant_message == "web done"


def test_new_prompt_in_other_session_does_not_drop_edits() -> None:
    d = Driver().send(h.prompt("s1", "A", h.LONG_PROMPT), h.edit("s1", "A"),
                      h.prompt("s2", "B", h.LONG_PROMPT), h.stop("s1", "A")).wait(SETTLE)
    assert len(d.lessons()) == 1


# -- deferred turns: four scenarios ------------------------

def test_scenario_single_deferred_turn() -> None:
    """Subagent edit arrives after Stop; one lesson at the notification turn's Stop."""
    d = Driver().send(
        h.prompt("s", "A", h.LONG_PROMPT),
        h.write("s", "A", "calc.py"),
        h.stop("s", "A", "subagent is working", running=("T1",)),
    ).wait(SETTLE)
    assert d.lessons() == []  # deferred
    d.send(
        h.edit("s", "A", "calc.py", agent_id="T1"),  # late subagent edit, parent prompt_id
        h.notification("s", "N", "T1"),
        h.stop("s", "N", "docstring added"),
    ).wait(SETTLE)
    [lesson] = d.lessons()
    assert lesson.prompt_id == "A" and lesson.prompt == h.LONG_PROMPT
    assert len(lesson.edits) == 2
    assert lesson.last_assistant_message == "docstring added"  # closing Stop
    assert len(d.reviews()) == 1  # the notification is not reviewed


def test_scenario_overlapping_turns() -> None:
    """A's subagent runs while B comes: B is not deferred, A closes when its task is gone."""
    d = Driver().send(
        h.prompt("s", "A", h.LONG_PROMPT), h.edit("s", "A", "a.py"),
        h.stop("s", "A", "A started T1", running=("T1",)),
        h.prompt("s", "B", h.LONG_PROMPT), h.edit("s", "B", "b.py"),
        h.stop("s", "B", "B done", running=("T1",)),  # T1 listed session-wide (assumed)
    ).wait(SETTLE)
    [b] = d.lessons()
    assert b.prompt_id == "B" and files(b) == ["b.py"]
    d.send(
        h.edit("s", "A", "a2.py", agent_id="T1"),
        h.notification("s", "N", "T1"),
        h.edit("s", "N", "a3.py"),  # main agent edit in the notification turn moves to A
        h.stop("s", "N", "T1 done"),
    ).wait(SETTLE)
    assert [l.prompt_id for l in d.lessons()] == ["B", "A"]
    a = d.lessons()[1]
    assert files(a) == ["a.py", "a2.py", "a3.py"] and a.last_assistant_message == "T1 done"


def test_scenario_timeout_after_interrupt() -> None:
    """No closing Stop: the deferred turn opens its lesson after the timeout; later edits are dropped."""
    d = Driver().send(
        h.prompt("s", "A", h.LONG_PROMPT), h.edit("s", "A", "a.py"),
        h.stop("s", "A", "working", running=("T1",)),
    ).wait(SETTLE)
    d.send(h.edit("s", "A", "a2.py", agent_id="T1"))  # resets the timer (last event)
    d.wait(TIMEOUT - 1)
    assert d.lessons() == []
    d.wait(1)
    [lesson] = d.lessons()
    assert files(lesson) == ["a.py", "a2.py"] and lesson.last_assistant_message == "working"
    d.send(h.edit("s", "A", "late.py", agent_id="T1"), h.notification("s", "N", "T1"), h.stop("s", "N"))
    d.wait(SETTLE)
    assert len(d.lessons()) == 1  # the late edit was dropped


def test_scenario_timeout_logs_without_content(caplog) -> None:
    caplog.set_level("INFO", logger="aftercode.turns")
    d = Driver().send(h.prompt("s", "A", h.LONG_PROMPT), h.stop("s", "A", running=("T1",))).wait(TIMEOUT + 1)
    d.send(h.edit("s", "A", "late.py", old="SECRET-OLD", new="SECRET-NEW", agent_id="T1"))
    text = caplog.text
    assert "turn=s/A" in text and "late.py" in text and "count=1" in text
    assert "SECRET" not in text


def test_scenario_unmatched_task_id_binds_to_previous_user_turn() -> None:
    d = Driver().send(
        h.prompt("s", "A", h.LONG_PROMPT), h.stop("s", "A")  # A closed, no edits
    ).wait(SETTLE)
    d.send(h.notification("s", "N", "UNKNOWN"), h.edit("s", "N", "n.py"), h.stop("s", "N", "notified")).wait(SETTLE)
    [lesson] = d.lessons()
    assert lesson.prompt_id == "A" and files(lesson) == ["n.py"]
    assert lesson.last_assistant_message == "notified"


def test_task_seen_earlier_does_not_defer_a_later_turn() -> None:
    d = Driver().send(h.prompt("s", "A", h.LONG_PROMPT), h.stop("s", "A", running=("T1",)))
    d.send(h.prompt("s", "B", h.LONG_PROMPT), h.edit("s", "B"), h.stop("s", "B", running=("T1",))).wait(SETTLE)
    assert [l.prompt_id for l in d.lessons()] == ["B"]


def test_notification_turn_spawning_new_task_keeps_owner_deferred() -> None:
    d = Driver().send(h.prompt("s", "A", h.LONG_PROMPT), h.edit("s", "A"), h.stop("s", "A", running=("T1",)))
    d.send(h.notification("s", "N", "T1"), h.stop("s", "N", running=("T2",))).wait(SETTLE)
    assert d.lessons() == []  # T2 belongs to A now
    d.send(h.notification("s", "M", "T2"), h.stop("s", "M", "all done")).wait(SETTLE)
    [lesson] = d.lessons()
    assert lesson.prompt_id == "A" and lesson.last_assistant_message == "all done"


def test_phase0_fixture_sequence() -> None:
    """The anonymized real capture groups into one lesson with both edits."""
    import json

    from .conftest import FIXTURES

    d = Driver()
    for f in sorted((FIXTURES / "hooks" / "subagent_session").glob("*.json")):
        d.send(json.loads(f.read_text()))
    d.wait(SETTLE)
    [lesson] = d.lessons()
    assert [e.tool for e in lesson.edits] == ["Write", "Edit"]
    assert lesson.last_assistant_message == "The docstring is in place in calc.py."
    assert len(d.reviews()) == 1
