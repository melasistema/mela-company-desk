"""Blocks of text put together to passages: what is embedded, found and quoted.

A passage breaks where a paragraph does and never goes over two pages, so that it can be quoted
with its page.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from .extract import Block

#: Characters: about 200 words.
SIZE = 1200


@dataclass(frozen=True)
class Passage:
    text: str
    page: int | None = None
    heading: str | None = None
    from_image: bool = False


def passages(blocks: Iterable[Block], size: int = SIZE) -> list[Passage]:
    found: list[Passage] = []
    waiting: list[str] = []
    place: tuple[int | None, str | None, bool] = (None, None, False)

    def finish() -> None:
        if waiting:
            found.append(Passage("\n".join(waiting), *place))
            waiting.clear()

    for block in blocks:
        here = (block.page, block.heading, block.from_image)
        for piece in _pieces(block.text, size):
            if here != place or sum(len(p) + 1 for p in waiting) + len(piece) > size:
                finish()
            place = here
            waiting.append(piece)
    finish()
    return found


def _pieces(text: str, size: int) -> Iterator[str]:
    """The text, cut at the ends of sentences if it is too long for one passage."""
    if len(text) <= size:
        yield text
        return
    piece = ""
    for sentence in re.split(r"(?<=[.!?;:])\s+|\n", text):
        while len(sentence) > size:
            if piece:
                yield piece
                piece = ""
            cut = sentence.rfind(" ", size // 2, size)
            cut = size if cut < 0 else cut
            yield sentence[:cut].strip()
            sentence = sentence[cut:].strip()
        if piece and len(piece) + 1 + len(sentence) > size:
            yield piece
            piece = ""
        piece = f"{piece} {sentence}".strip()
    if piece:
        yield piece
