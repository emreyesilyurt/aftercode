"""The aftercode TUI: header, Live / Lessons / Review tabs, footer."""

from __future__ import annotations

import json
from typing import Any, Callable

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import DataTable, Footer, ListItem, ListView, Select, Static, TabbedContent, TabPane

from ..engine import LESSON, PROMPT, Card
from ..monitor import Monitor
from .cards import render_card, render_lesson_row
from .clipboard import copy_text


class CardItem(ListItem):
    def __init__(self, card: Card) -> None:
        self.card = card
        self.selected = False
        self.body = Static(render_card(card))
        super().__init__(self.body)

    def set_selected(self, selected: bool) -> None:
        if selected != self.selected:
            self.selected = selected
            self.body.update(render_card(self.card, selected))


class LessonItem(ListItem):
    def __init__(self, row: dict[str, Any]) -> None:
        self.row = row
        super().__init__(Static(f"{row['domain']} · {row['topic']} · {str(row['ts'])[:10]}"))


class AftercodeApp(App[None]):
    TITLE = "aftercode"
    CSS = """
    Screen { background: $background; }
    #header { height: 1; padding: 0 1; background: $panel; color: $text; text-style: bold; }
    #cards, #lesson-list { height: 1fr; background: $background; }
    #cards > ListItem { padding: 0; background: $background; }
    #cards > ListItem.-highlight { background: $background; }
    #lesson-list { height: 1fr; max-height: 12; border-bottom: solid $panel; }
    #lesson-detail { height: auto; }
    #lessons-pane, #review-pane { height: 1fr; }
    #review-topics, #issue-tags { height: auto; max-height: 50%; margin-bottom: 1; }
    .section { color: $text-muted; text-style: bold; padding: 0 1; }
    TabPane { padding: 0; }
    """
    BINDINGS = [
        # Tab keys are hidden from the footer: the tab bar already shows them, and 60 columns are tight.
        Binding("1", "tab('live')", "Live", show=False),
        Binding("2", "tab('lessons')", "Lessons", show=False),
        Binding("3", "tab('review')", "Review", show=False),
        Binding("f", "mark('review')", "Review"),
        Binding("k", "mark('known')", "Known"),
        Binding("c", "copy", "Copy"),
        Binding("l", "toggle_lang", "Lang"),
        Binding("p", "pause", "Pause"),
        Binding("q", "quit", "Quit"),
        Binding("t", "translate", "Translate"),
    ]

    def __init__(self, monitor: Monitor, auth_mode: str = "plan", start_workers: bool = True) -> None:
        super().__init__()
        self.monitor = monitor
        self.engine = monitor.engine
        self.store = monitor.engine.store
        self.auth_mode = auth_mode
        self._start_workers = start_workers
        self._domain: str | None = None
        self.last_copy_method: str | None = None
        # Held directly: the poll timer can fire while the screen is being torn down, when queries fail.
        self.header = Static(id="header")
        monitor.engine.on_card = lambda card: self._from_any_thread(lambda: self.add_card(card))
        monitor.engine.on_state = lambda: self._from_any_thread(self.refresh_header)

    def _from_any_thread(self, fn: Callable[[], Any]) -> None:
        try:
            self.call_from_thread(fn)
        except RuntimeError:  # already on the app thread
            fn()

    # -- layout --------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield self.header
        with TabbedContent(initial="live"):
            with TabPane("Live", id="live"):
                yield ListView(id="cards")
            with TabPane("Lessons", id="lessons"):
                with Vertical(id="lessons-pane"):
                    yield Select([], prompt="All domains", id="domain")
                    yield ListView(id="lesson-list")
                    yield Static(id="lesson-detail")
            with TabPane("Review", id="review"):
                with Vertical(id="review-pane"):
                    yield Static("Topics to review", classes="section")
                    yield DataTable(id="review-topics", cursor_type="row")
                    yield Static("Prompt issues", classes="section", id="issue-tags-title")
                    yield DataTable(id="issue-tags", cursor_type="row")
        yield Footer(compact=True)  # compact: f, k, c, l, p, q fit in 60 columns

    def on_mount(self) -> None:
        self.query_one("#review-topics", DataTable).add_columns("domain", "topic", "seen", "last seen")
        self.query_one("#issue-tags", DataTable).add_columns("issue tag", "count")
        if not self.monitor.cfg.prompt_review.enabled:
            for widget_id in ("#issue-tags-title", "#issue-tags"):
                self.query_one(widget_id).display = False
        self.refresh_header()
        self.refresh_lessons()
        self.refresh_review()
        if self._start_workers:
            self.engine.start_workers()
        self.set_interval(self.monitor.cfg.spool.poll_ms / 1000, self.poll)
        self._focus_tab("live")

    def poll(self) -> None:
        self.monitor.poll()
        self.refresh_header()

    # -- rendering -----------------------------------------------------------

    def header_text(self) -> str:
        cfg = self.monitor.cfg
        n = len(self.monitor.sessions)
        calls = self.store.calls_today()
        return (f"{self.engine.status()} · {n} session{'s' if n != 1 else ''} · {self.engine.lang.upper()}"
                f" · {calls}/{cfg.evaluator.max_calls_per_day} calls · {self.auth_mode}")

    def refresh_header(self) -> None:
        self.header.update(self.header_text())

    def add_card(self, card: Card) -> None:
        cards = self.query_one("#cards", ListView)
        cards.insert(0, [CardItem(card)])
        cards.index = 0
        # Inserting at index 0 keeps index == 0, so no Highlighted event fires: sync the frame here.
        self.call_after_refresh(self._sync_card_selection)
        if card.kind == LESSON:
            self.refresh_lessons()
        self.refresh_header()

    def refresh_lessons(self) -> None:
        select = self.query_one("#domain", Select)
        domains = self.store.domains()
        current = self._domain
        select.set_options([(d, d) for d in domains])
        if current in domains:
            select.value = current
        rows = self.store.lessons(self._domain)
        for r in rows:
            r["pitfalls"] = json.loads(r.get("pitfalls_json") or "[]")
        lv = self.query_one("#lesson-list", ListView)
        lv.clear()
        lv.extend(LessonItem(r) for r in rows)
        if rows:
            self.call_after_refresh(lambda: setattr(lv, "index", 0))
        self.query_one("#lesson-detail", Static).update(render_lesson_row(rows[0]) if rows else "No lessons yet.")

    def refresh_review(self) -> None:
        topics = self.query_one("#review-topics", DataTable)
        topics.clear()
        for r in self.store.review_topics():
            # Date only: date and time do not fit next to a long topic at 60 columns.
            topics.add_row(r["domain"], r["topic"], str(r["seen_count"]), str(r["last_seen"])[:10])
        if not self.monitor.cfg.prompt_review.enabled:
            return
        tags = self.query_one("#issue-tags", DataTable)
        tags.clear()
        for r in self.store.issue_tag_counts():
            tags.add_row(r["issue_tag"], str(r["n"]))

    # -- events --------------------------------------------------------------

    def _sync_card_selection(self) -> None:
        cards = self.query_one("#cards", ListView)
        current = cards.highlighted_child
        for item in cards.query(CardItem):
            item.set_selected(item is current)

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if event.list_view.id == "cards":
            self._sync_card_selection()
        elif event.list_view.id == "lesson-list" and isinstance(event.item, LessonItem):
            self.query_one("#lesson-detail", Static).update(render_lesson_row(event.item.row))

    def on_select_changed(self, event: Select.Changed) -> None:
        value = event.value
        self._domain = value if isinstance(value, str) else None
        self.refresh_lessons()

    # -- selection helpers -----------------------------------------------------

    def _active_tab(self) -> str:
        return self.query_one(TabbedContent).active

    def selected_card(self) -> Card | None:
        item = self.query_one("#cards", ListView).highlighted_child
        return item.card if isinstance(item, CardItem) else None

    def _selected_topic(self) -> tuple[str, str] | None:
        if self._active_tab() == "lessons":
            item = self.query_one("#lesson-list", ListView).highlighted_child
            if isinstance(item, LessonItem):
                return item.row["domain"], item.row["topic"]
            return None
        card = self.selected_card()
        if card is not None and card.kind == LESSON:
            return card.data["domain"], card.data["topic"]
        return None

    # -- actions -------------------------------------------------------------

    def _focus_tab(self, tab: str) -> None:
        target = {"live": "#cards", "lessons": "#lesson-list", "review": "#review-topics"}[tab]
        self.query_one(target).focus()

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        tab = event.pane.id or "live"
        if tab == "review":
            self.refresh_review()
        self._focus_tab(tab)

    def action_tab(self, tab: str) -> None:
        self.query_one(TabbedContent).active = tab
        if tab == "review":
            self.refresh_review()
        self._focus_tab(tab)

    def action_mark(self, status: str) -> None:
        topic = self._selected_topic()
        if topic is None:
            self.notify("Select a lesson first.", severity="warning")
            return
        self.store.set_topic_status(topic[0], topic[1], status)
        self.refresh_review()
        self.notify(f"{topic[0]} / {topic[1]} → {status}")

    def action_toggle_lang(self) -> None:
        lang = self.engine.toggle_lang()
        self.refresh_header()
        self.notify(f"Content language for new jobs: {lang.upper()}")

    def action_translate(self) -> None:
        card = self.selected_card()
        if card is None or card.kind not in (PROMPT, LESSON):
            self.notify("Select a PROMPT or LESSON card.", severity="warning")
            return
        if self.engine.retranslate(card) is None:
            self.notify("Not possible now (paused or daily cap).", severity="warning")
        else:
            self.notify("Translating (1 evaluator call)…")

    def action_copy(self) -> None:
        card = self.selected_card()
        rewrite = card.data.get("rewrite") if card is not None and card.kind == PROMPT else None
        if not rewrite:
            self.notify("Select a PROMPT card with a rewrite.", severity="warning")
            return
        self.last_copy_method = copy_text(rewrite, self.copy_to_clipboard)
        self.notify("Rewrite copied.")

    def action_pause(self) -> None:
        paused = self.engine.toggle_pause()
        self.refresh_header()
        self.notify("Paused" if paused else "Resumed")
