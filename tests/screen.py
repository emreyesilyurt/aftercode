"""Turn a Textual SVG screenshot into plain text lines (for assertions and text dumps)."""

from __future__ import annotations

import html
import re

_TEXT = re.compile(r'<text[^>]*?\bx="([\d.]+)"[^>]*?\by="([\d.]+)"[^>]*>(.*?)</text>', re.S)


def svg_to_text(svg: str, char_width: float = 12.2) -> str:
    rows: dict[float, list[tuple[float, str]]] = {}
    for x, y, raw in _TEXT.findall(svg):
        rows.setdefault(float(y), []).append((float(x), html.unescape(re.sub(r"<[^>]+>", "", raw))))
    lines = []
    for y in sorted(rows):
        line = ""
        for x, chunk in sorted(rows[y]):
            col = round(x / char_width)
            line = line.ljust(col) + chunk if col >= len(line) else line + chunk
        lines.append(line.replace("\xa0", " ").rstrip())
    return "\n".join(lines)
