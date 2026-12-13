"""Rich renderables for cards and lesson details."""

from __future__ import annotations

from typing import Any

from rich import box
from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..engine import ERROR, LESSON, PROMPT, Card

BORDER = {PROMPT: "cyan", LESSON: "green", ERROR: "red"}
TITLE_MARGIN = 5  # a Rich panel shows a title of at most (width - 5) cells; longer ones are cut


class FitTitlePanel:
    """A Panel whose title is the first candidate that fits the width it gets.

    Candidates go from full to short, so a narrow pane drops the least useful parts
    of the title instead of cutting off its end (the topic and the seen count).
    """

    def __init__(self, titles: list[str], style: str, **panel_kw: Any) -> None:
        self.titles = titles
        self.style = style
        self.panel_kw = panel_kw

    def title_for(self, width: int) -> str:
        limit = width - TITLE_MARGIN
        return next((t for t in self.titles if Text(t).cell_len <= limit), self.titles[-1])

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        title = Text(self.title_for(options.max_width), style=self.style)
        yield Panel(title=title, **self.panel_kw)


def _rows(rows: list[tuple[str, RenderableType]]) -> Table:
    t = Table.grid(padding=(0, 1), expand=True)
    t.add_column(style="bold dim", no_wrap=True)
    t.add_column(ratio=1, overflow="fold")
    for label, value in rows:
        t.add_row(label, value)
    return t


def lesson_body(lesson: dict[str, Any]) -> Table:
    snippet = lesson.get("snippet") or {}
    rows: list[tuple[str, RenderableType]] = [
        (label, Text(str(lesson.get(key) or "")))
        for label, key in (("KEY POINT", "key_point"), ("WHY HERE", "why_here"))
        if lesson.get(key)  # the word limit can drop why_here entirely
    ]
    code = str(snippet.get("code", ""))
    if code:
        rows.append(("SNIPPET", Text(code, style="yellow")))
    for i, pit in enumerate(lesson.get("pitfalls") or []):
        rows.append(("WATCH OUT" if i == 0 else "", Text(f"• {pit}")))
    return _rows(rows)


def render_card(card: Card, selected: bool = False) -> FitTitlePanel:
    color = BORDER.get(card.kind, "white")
    if card.kind == PROMPT:
        d = card.data
        titles = [f"PROMPT · {card.project} · {card.time}", f"PROMPT · {card.time}"]
        if d.get("verdict") == "ok":
            body: RenderableType = Text("OK · nothing to improve", style="green")
            subtitle = None
        else:
            body = Group(
                Text(f"IMPROVE · {d.get('issue_tag', '')}", style="bold yellow"),
                _rows([("Issue", Text(str(d.get("issue", "")))), ("Rewrite", Text(str(d.get("rewrite", ""))))]),
            )
            subtitle = "[c] copy  [t] translate"
    elif card.kind == LESSON:
        d = card.data
        seen = f" · {card.seen_count}×" if card.seen_count else ""
        titles = [
            f"LESSON · {card.project} · {d.get('domain', '')} / {d.get('topic', '')}{seen}",
            f"LESSON · {d.get('domain', '')} / {d.get('topic', '')}{seen}",  # narrow pane: drop the project
            f"LESSON · {d.get('topic', '')}{seen}",  # still too long: drop the domain too
        ]
        body = lesson_body(d)
        subtitle = "[f] review  [k] known  [t] translate"
    else:
        titles = [f"ERROR · {card.project} · {card.time}", f"ERROR · {card.time}"]
        first = (card.message or "evaluator failed").splitlines()[0][:300]
        body = Text(first, style="red")
        subtitle = "details: ~/.aftercode/aftercode.log"
    return FitTitlePanel(
        titles,
        f"bold {color}",
        renderable=body,
        title_align="left",
        subtitle=Text(subtitle) if subtitle else None,  # plain text: "[f]" is not markup
        subtitle_align="right",
        border_style=f"bold {color}" if selected else color,
        box=box.HEAVY if selected else box.ROUNDED,
        padding=(0, 1),
    )


def render_lesson_row(row: dict[str, Any]) -> Panel:
    lesson = {
        "key_point": row.get("key_point", ""),
        "why_here": row.get("why_here", ""),
        "snippet": {"code": row.get("snippet_code", ""), "file": row.get("snippet_file", "")},
        "pitfalls": row.get("pitfalls", []),
    }
    title = f"{row.get('domain', '')} / {row.get('topic', '')} · {row.get('project', '')} · {str(row.get('ts', ''))[:16]}"
    return Panel(lesson_body(lesson), title=Text(title, style="bold green"), title_align="left",
                 border_style="green", box=box.ROUNDED, padding=(0, 1))
