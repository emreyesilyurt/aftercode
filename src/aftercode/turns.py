"""Turn grouping.

A pure state machine: ``handle(event, now)`` and ``tick(now)`` return the jobs
to open. Time is passed in, so tests drive it with a fake clock.

Rules, in short:
- Turn key = (session_id, prompt_id). Edits accumulate under their key.
- A Stop opens a lesson after ``stop_settle_s`` if the turn has new edits,
  unless the turn is ``deferred``.
- A turn is ``deferred`` while a background subagent that first appeared in
  its own Stop is still running. It closes at the first Stop in the session
  that shows none of its task ids running, or after ``deferred_timeout_s``
  without any event for it. Edits arriving after a timeout are dropped.
- A ``<task-notification>`` turn is not a request of its own: it binds to the
  turn that owns its task id (fallback: the previous user turn); its edits
  move to that turn and its Stop is the bound turn's closing Stop.
- A new prompt drops the edits of turns in the session that never stopped
  (interrupted turns).
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass, field

from .events import Edit, EditEvent, Event, PromptEvent, StopEvent, project_name

log = logging.getLogger("aftercode.turns")

MAX_TURNS_PER_SESSION = 50


@dataclass(frozen=True)
class PromptReviewRequest:
    session_id: str
    prompt_id: str
    project: str
    prompt: str
    previous_prompts: tuple[str, ...]


@dataclass(frozen=True)
class LessonRequest:
    session_id: str
    prompt_id: str
    project: str
    cwd: str
    prompt: str
    last_assistant_message: str
    edits: tuple[Edit, ...]


Request = PromptReviewRequest | LessonRequest


@dataclass
class Turn:
    session_id: str
    prompt_id: str
    cwd: str
    prompt: str | None  # None: the prompt was never seen (monitor started mid-turn)
    is_notification: bool = False
    bound_to: str | None = None
    pending: list[Edit] = field(default_factory=list)
    stopped: bool = False
    task_ids: set[str] = field(default_factory=set)
    deferred: bool = False
    timed_out: bool = False
    last_event: float = 0.0
    last_stop_message: str = ""

    @property
    def key(self) -> str:
        return f"{self.session_id}/{self.prompt_id}"


@dataclass
class _Session:
    turns: "OrderedDict[str, Turn]" = field(default_factory=OrderedDict)
    seen_tasks: set[str] = field(default_factory=set)
    task_owner: dict[str, str] = field(default_factory=dict)
    user_prompts: list[str] = field(default_factory=list)
    last_user_turn: str | None = None
    settles: list[tuple[float, StopEvent, str]] = field(default_factory=list)


def _log_dropped(reason: str, turn_key: str, edits: list[Edit]) -> None:
    # Content-free on purpose: turn key, file paths and counts only.
    counts: dict[str, int] = {}
    for e in edits:
        counts[e.file] = counts.get(e.file, 0) + 1
    for file, n in counts.items():
        log.info("dropped edits (%s): turn=%s file=%s count=%d", reason, turn_key, file, n)


class TurnTracker:
    def __init__(self, stop_settle_s: float, deferred_timeout_s: float, context_prompts: int) -> None:
        self.stop_settle_s = stop_settle_s
        self.deferred_timeout_s = deferred_timeout_s
        self.context_prompts = context_prompts
        self._sessions: dict[str, _Session] = {}

    # -- helpers -------------------------------------------------------------

    def _session(self, session_id: str) -> _Session:
        return self._sessions.setdefault(session_id, _Session())

    def _turn(self, sess: _Session, session_id: str, prompt_id: str, cwd: str, now: float) -> Turn:
        turn = sess.turns.get(prompt_id)
        if turn is None:
            turn = Turn(session_id, prompt_id, cwd, prompt=None, last_event=now)
            sess.turns[prompt_id] = turn
        return turn

    def _prune(self, sess: _Session) -> None:
        while len(sess.turns) > MAX_TURNS_PER_SESSION:
            for pid, t in sess.turns.items():
                if not t.deferred and pid != sess.last_user_turn:
                    del sess.turns[pid]
                    break
            else:
                return

    def _lesson(self, turn: Turn, last_message: str) -> LessonRequest:
        edits = tuple(turn.pending)
        turn.pending = []
        return LessonRequest(
            turn.session_id, turn.prompt_id, project_name(turn.cwd), turn.cwd, turn.prompt or "", last_message, edits
        )

    def pending_turns(self) -> list[Turn]:
        """Turns with state worth showing or testing (deferred or holding edits)."""
        return [t for s in self._sessions.values() for t in s.turns.values() if t.deferred or t.pending]

    # -- events --------------------------------------------------------------

    def handle(self, event: Event, now: float) -> list[Request]:
        if isinstance(event, PromptEvent):
            return self._on_prompt(event, now)
        if isinstance(event, EditEvent):
            self._on_edit(event, now)
        elif isinstance(event, StopEvent):
            self._on_stop(event, now)
        return []

    def _on_prompt(self, ev: PromptEvent, now: float) -> list[Request]:
        sess = self._session(ev.session_id)
        for t in sess.turns.values():
            if not t.stopped and t.pending and t.prompt_id != ev.prompt_id:
                _log_dropped("interrupted turn", t.key, t.pending)
                t.pending = []
        if ev.prompt_id in sess.turns and sess.turns[ev.prompt_id].prompt is not None:
            return []  # duplicate delivery
        turn = self._turn(sess, ev.session_id, ev.prompt_id, ev.cwd, now)
        turn.prompt = ev.prompt
        turn.cwd = ev.cwd or turn.cwd
        turn.last_event = now
        if ev.is_notification:
            turn.is_notification = True
            task_id = ev.notification_task_id
            bound = sess.task_owner.get(task_id) if task_id else None
            turn.bound_to = bound or sess.last_user_turn
            owner = sess.turns.get(turn.bound_to) if turn.bound_to else None
            if owner is not None:
                owner.last_event = now
            self._prune(sess)
            return []
        previous = tuple(sess.user_prompts[-self.context_prompts:]) if self.context_prompts else ()
        sess.user_prompts.append(ev.prompt)
        del sess.user_prompts[: -max(self.context_prompts, 1)]
        sess.last_user_turn = ev.prompt_id
        self._prune(sess)
        return [PromptReviewRequest(ev.session_id, ev.prompt_id, project_name(ev.cwd), ev.prompt, previous)]

    def _on_edit(self, ev: EditEvent, now: float) -> None:
        sess = self._session(ev.session_id)
        turn = self._turn(sess, ev.session_id, ev.prompt_id, ev.cwd, now)
        turn.last_event = now
        target = turn
        if turn.is_notification:
            target = sess.turns.get(turn.bound_to) if turn.bound_to else None
            if target is None:
                _log_dropped("notification without a bound turn", turn.key, [ev.edit])
                return
        if target.timed_out:
            _log_dropped("after deferred timeout", target.key, [ev.edit])
            return
        target.pending.append(ev.edit)
        target.last_event = now

    def _on_stop(self, ev: StopEvent, now: float) -> None:
        sess = self._session(ev.session_id)
        turn = self._turn(sess, ev.session_id, ev.prompt_id, ev.cwd, now)
        turn.stopped = True
        turn.last_event = now
        turn.last_stop_message = ev.last_assistant_message
        owner = turn
        if turn.is_notification and turn.bound_to and turn.bound_to in sess.turns:
            owner = sess.turns[turn.bound_to]
        new_tasks = ev.running_task_ids - sess.seen_tasks
        sess.seen_tasks |= ev.running_task_ids
        for tid in new_tasks:
            sess.task_owner[tid] = owner.prompt_id
        owner.task_ids |= new_tasks
        if not owner.timed_out and owner.task_ids & ev.running_task_ids:
            owner.deferred = True
        owner.last_event = now
        owner.last_stop_message = ev.last_assistant_message
        sess.settles.append((now + self.stop_settle_s, ev, owner.prompt_id))

    # -- time ----------------------------------------------------------------

    def tick(self, now: float) -> list[Request]:
        out: list[Request] = []
        for sess in self._sessions.values():
            due = [s for s in sess.settles if s[0] <= now]
            if due:
                sess.settles = [s for s in sess.settles if s[0] > now]
                for _, stop, owner_pid in due:
                    out.extend(self._settle(sess, stop, owner_pid))
            for t in sess.turns.values():
                if t.deferred and now - t.last_event >= self.deferred_timeout_s:
                    t.deferred = False
                    t.timed_out = True
                    log.info("deferred turn timed out: turn=%s edits=%d", t.key, len(t.pending))
                    if t.pending:
                        out.append(self._lesson(t, t.last_stop_message))
        return out

    def _settle(self, sess: _Session, stop: StopEvent, owner_pid: str) -> list[Request]:
        out: list[Request] = []
        running = stop.running_task_ids
        for t in sess.turns.values():
            if t.is_notification or t.timed_out:
                continue
            if t.deferred:
                if t.task_ids & running:
                    continue
                t.deferred = False
                t.last_stop_message = stop.last_assistant_message
                if t.pending:
                    out.append(self._lesson(t, stop.last_assistant_message))
            elif t.prompt_id == owner_pid and t.pending:
                out.append(self._lesson(t, stop.last_assistant_message))
        return out
