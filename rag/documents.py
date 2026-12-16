"""Turns files into plain text, and text into overlapping pieces."""

import re
from functools import cache
from pathlib import Path

PLAIN = {".txt", ".md"}
CONVERTED = {".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm", ".csv", ".json", ".xml", ".epub"}


@cache
def _converter():
    from markitdown import MarkItDown

    return MarkItDown()


def read(path: Path) -> str:
    if path.suffix.lower() in PLAIN:
        text = path.read_text(encoding="utf-8", errors="replace")
    else:
        text = _converter().convert(path).text_content
    text = text.replace("\r\n", "\n").replace("\x0c", "\n\n")
    # "<|" opens Qwen's control tokens. A document must not be able to write one into a prompt.
    text = text.replace("<|", "< |")
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def spans(text: str, size: int) -> list[tuple[int, int]]:
    """Cuts text into overlapping (start, end) pieces of at most `size` characters, ending each one at
    the best break nearby: a paragraph, else a line, a sentence, a word."""
    pieces, start = [], 0
    while True:
        end = min(start + size, len(text))
        if end < len(text):
            end = _break_before(text, start + size // 2, end)
        pieces.append((start, end))
        if end == len(text):
            return pieces
        overlap_start = end - size // 8
        space = re.compile(r"\s").search(text, overlap_start, end)
        start = space.end() if space else overlap_start


def _break_before(text: str, low: int, high: int) -> int:
    for separator in ("\n\n", "\n", ". ", " "):
        found = text.rfind(separator, low, high)
        if found != -1:
            return found + len(separator)
    return high
