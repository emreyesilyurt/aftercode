"""Job queue, evaluator calls and card production.

``Engine.submit`` turns tracker requests into jobs; workers run them through
the ``Evaluator`` interface and hand ``Card`` objects to the UI callback.
Tests call ``drain()`` to run jobs synchronously with a fake evaluator.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime
from importlib.resources import files
from typing import Any, Callable

from . import filters, schemas
from .config import Config
from .evaluator import EvalRequest, EvalResult, Evaluator
from .store import Store
from .turns import LessonRequest, PromptReviewRequest, Request

log = logging.getLogger("aftercode.engine")

PROMPT, LESSON, ERROR = "PROMPT", "LESSON", "ERROR"


def load_prompt(name: str) -> str:
    return files("aftercode").joinpath("prompts", f"{name}.md").read_text(encoding="utf-8")


def cut(text: str, limit: int) -> str:
    """Cut job input text to ``limit`` characters, marking the cut with …."""
    return text if len(text) <= limit else text[: max(limit - 1, 0)] + "…"


def render_prompts(cfg: Config) -> dict[str, str]:
    """Fill the config limits into the packaged system prompts."""
    values = {
        "rewrite_max_words": cfg.prompt_review.rewrite_max_words,
        "snippet_max_lines": cfg.lesson.snippet_max_lines,
        "max_pitfalls": cfg.lesson.max_pitfalls,
        "max_words": cfg.lesson.max_words,
    }
    out = {}
    for name in ("prompt_review", "lesson"):
        text = load_prompt(name)
        for key, value in values.items():
            text = text.replace("{" + key + "}", str(value))
        out[name] = text
    return out


@dataclass(frozen=True)
class Job:
    kind: str  # "prompt_review" | "lesson"
    session_id: str
    prompt_id: str
    project: str
    model: str
    payload: dict[str, Any]
    retranslation: bool = False

    @property
    def lang(self) -> str:
        return str(self.payload.get("lang", "en"))


@dataclass
class Card:
    kind: str  # PROMPT | LESSON | ERROR
    project: str
    session_id: str
    prompt_id: str
    lang: str
    data: dict[str, Any] = field(default_factory=dict)
    seen_count: int | None = None
    message: str = ""
    job: Job | None = None
    time: str = field(default_factory=lambda: datetime.now().strftime("%H:%M"))


class Engine:
    def __init__(
        self,
        cfg: Config,
        store: Store,
        evaluator: Evaluator,
        on_card: Callable[[Card], None] = lambda c: None,
        on_state: Callable[[], None] = lambda: None,
    ) -> None:
        self.cfg = cfg
        self.store = store
        self.evaluator = evaluator
        self.on_card = on_card
        self.on_state = on_state
        self.lang = cfg.lang
        self.paused = False
        self.auth_error = False
        self.word_limit_cuts = 0  # lessons cut to lesson.max_words since start (logged)
        self._queue: deque[Job] = deque()
        self._running = 0
        self._cv = threading.Condition()
        self._workers: list[threading.Thread] = []
        self._stopping = False
        self._prompts = render_prompts(cfg)

    # -- state ---------------------------------------------------------------

    @property
    def evaluating(self) -> int:
        with self._cv:
            return self._running

    @property
    def queued(self) -> int:
        with self._cv:
            return len(self._queue)

    def cap_reached(self) -> bool:
        return self.store.calls_today() >= self.cfg.evaluator.max_calls_per_day

    def status(self) -> str:
        if self.auth_error:
            return "AUTH ERROR"
        if self.cap_reached():
            return "CAP REACHED"
        if self.paused:
            return "PAUSED"
        n = self.evaluating
        return f"EVALUATING {n}" if n else "LISTENING"

    def toggle_lang(self) -> str:
        self.lang = "en" if self.lang == "tr" else "tr"
        self.on_state()
        return self.lang

    def toggle_pause(self) -> bool:
        self.paused = not self.paused
        self.on_state()
        return self.paused

    # -- job creation ----------------------------------------------------------

    def submit(self, request: Request) -> Job | None:
        """Build a job for a tracker request, or return None when a skip rule applies."""
        if isinstance(request, PromptReviewRequest) and not self.cfg.prompt_review.enabled:
            return None  # prompt review is turned off in config
        if self.paused:
            log.info("skipped %s: paused", type(request).__name__)
            return None
        if self.cap_reached():
            log.info("skipped %s: daily cap reached", type(request).__name__)
            self.on_state()
            return None
        job = self._build_job(request)
        if job is None:
            return None
        with self._cv:
            if job.kind == "prompt_review":
                # A newer prompt makes a queued review of the same session obsolete.
                self._queue = deque(
                    j for j in self._queue
                    if not (j.kind == "prompt_review" and j.session_id == job.session_id and not j.retranslation)
                )
            self._queue.append(job)
            self._cv.notify()
        self.on_state()
        return job

    def _build_job(self, request: Request) -> Job | None:
        if isinstance(request, PromptReviewRequest):
            reason = filters.prompt_skip_reason(request.prompt, self.cfg.prompt_review)
            if reason:
                log.info("prompt review skipped: %s", reason)
                return None
            payload = {
                "kind": "prompt_review",
                "lang": self.lang,
                "project": request.project,
                "prompt": cut(request.prompt, self.cfg.prompt_review.input_prompt_chars),
                "previous_prompts": [cut(p, self.cfg.prompt_review.input_previous_chars)
                                     for p in request.previous_prompts],
            }
            return Job("prompt_review", request.session_id, request.prompt_id, request.project,
                       self.cfg.models.prompt_review, payload)
        edits = filters.filter_edits(request.edits, request.cwd, self.cfg.capture)
        if not edits:
            log.info("lesson skipped: no edits left after filters (turn=%s/%s)", request.session_id, request.prompt_id)
            return None
        payload = {
            "kind": "lesson",
            "lang": self.lang,
            "project": request.project,
            "prompt": cut(request.prompt, self.cfg.prompt_review.input_prompt_chars),
            "last_assistant_message": request.last_assistant_message,
            "edits": [e.as_job_input() for e in edits],
            "topics": self.store.topics_for_job(self.cfg.lesson.topics_limit),
        }
        return Job("lesson", request.session_id, request.prompt_id, request.project, self.cfg.models.lesson, payload)

    def retranslate(self, card: Card) -> Job | None:
        """Re-run a card's job in the other language (one evaluator call, `t` key)."""
        if card.job is None or self.paused or self.cap_reached():
            return None
        other = "en" if card.job.lang == "tr" else "tr"
        job = replace(card.job, payload={**card.job.payload, "lang": other}, retranslation=True)
        with self._cv:
            self._queue.append(job)
            self._cv.notify()
        self.on_state()
        return job

    # -- running -------------------------------------------------------------

    def _request_for(self, job: Job) -> EvalRequest:
        schema = (schemas.prompt_review_schema() if job.kind == "prompt_review"
                  else schemas.lesson_schema(self.cfg.lesson))
        return EvalRequest(job.kind, job.model, self._prompts[job.kind], schema, job.payload)

    def _pop(self) -> Job | None:
        with self._cv:
            if not self._queue:
                return None
            self._running += 1
            return self._queue.popleft()

    def run_job(self, job: Job) -> Card | None:
        try:
            if self.cap_reached():
                log.info("dropped %s job: daily cap reached", job.kind)
                return None
            self.on_state()
            result = self.evaluator.evaluate(self._request_for(job))
            self.store.add_call(kind=job.kind, model=job.model, ok=result.ok,
                                cost_usd=result.cost_usd, duration_ms=result.duration_ms)
            self.auth_error = result.auth_error
            card = self._card_for(job, result)
            if card is not None:
                self.on_card(card)
            return card
        except Exception as exc:  # never let one job kill a worker
            log.exception("job failed")
            card = Card(ERROR, job.project, job.session_id, job.prompt_id, job.lang, message=str(exc), job=job)
            self.on_card(card)
            return card
        finally:
            with self._cv:
                self._running -= 1
            self.on_state()

    def _error(self, job: Job, message: str) -> Card:
        log.error("%s job failed (turn=%s/%s): %s", job.kind, job.session_id, job.prompt_id, message)
        return Card(ERROR, job.project, job.session_id, job.prompt_id, job.lang, message=message, job=job)

    def _card_for(self, job: Job, result: EvalResult) -> Card | None:
        if not result.ok or result.output is None:
            return self._error(job, result.error or "evaluator failed")
        out = result.output
        if job.kind == "prompt_review":
            if not schemas.valid_prompt_review(out):
                return self._error(job, "prompt review output does not match the schema")
            review = filters.enforce_rewrite_limit(out, self.cfg.prompt_review)
            if not job.retranslation:
                self.store.add_prompt_review(
                    session_id=job.session_id, prompt_id=job.prompt_id, project=job.project,
                    prompt_text=job.payload["prompt"], review=review, lang=job.lang, model=job.model,
                    max_prompt_chars=self.cfg.store.max_prompt_chars,
                )
            return Card(PROMPT, job.project, job.session_id, job.prompt_id, job.lang, data=review, job=job)

        if not schemas.valid_lesson(out):
            return self._error(job, "lesson output does not match the schema")
        if out["skip"]:
            log.info("lesson skipped by evaluator (turn=%s/%s)", job.session_id, job.prompt_id)
            return None
        lesson, cut = filters.limit_lesson(out, self.cfg.lesson)
        if cut is not None:
            self.word_limit_cuts += 1
            log.info(
                "lesson over lesson.max_words: %d > %d words (over by %d; #%d this run); dropped %d pitfall(s) "
                "and %d sentence(s); now %d words%s",
                cut.words_before, cut.max_words, cut.words_before - cut.max_words, self.word_limit_cuts,
                cut.dropped_pitfalls, cut.dropped_sentences, cut.words_after,
                "; first sentence alone is still over the limit" if cut.still_over else "",
            )
        lesson["domain"] = lesson["domain"].strip().lower()
        lesson["topic"] = lesson["topic"].strip().lower()
        known = self.store.topic(lesson["domain"], lesson["topic"])
        if known and known["status"] == "known":
            # `k` means never teach this again, even if the evaluator ignores it.
            log.info("lesson suppressed: topic %s/%s is known", lesson["domain"], lesson["topic"])
            return None
        seen = known["seen_count"] if known else 0
        if not job.retranslation:
            _, seen = self.store.add_lesson(session_id=job.session_id, prompt_id=job.prompt_id,
                                            project=job.project, lesson=lesson, lang=job.lang, model=job.model)
        return Card(LESSON, job.project, job.session_id, job.prompt_id, job.lang, data=lesson,
                    seen_count=seen, job=job)

    def drain(self) -> list[Card]:
        """Run every queued job in this thread (tests and replay)."""
        cards: list[Card] = []
        while (job := self._pop()) is not None:
            card = self.run_job(job)
            if card is not None:
                cards.append(card)
        return cards

    def start_workers(self) -> None:
        for i in range(self.cfg.evaluator.max_parallel):
            t = threading.Thread(target=self._worker, name=f"aftercode-worker-{i}", daemon=True)
            t.start()
            self._workers.append(t)

    def stop_workers(self) -> None:
        with self._cv:
            self._stopping = True
            self._cv.notify_all()

    def _worker(self) -> None:
        while True:
            with self._cv:
                while not self._queue and not self._stopping:
                    self._cv.wait()
                if self._stopping:
                    return
            job = self._pop()
            if job is not None:
                self.run_job(job)
