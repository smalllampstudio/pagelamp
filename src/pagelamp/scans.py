"""The words of a scanned page in the order in which they are read.

Text recognition gives pieces of lines with their places. The size of a piece follows its letters
("so" is lower than "that"), so the layout made for real text takes small words for lines of
their own. Here a page is cut into columns and blocks where it is white, and a line is what
stands at one height."""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

_EAST = re.compile(r"[\u3001-\u303f\u3041-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff01-\uff60]")  # no space between words
_LEAN = 6  # long lines that show how far the page was turned


@dataclass
class _Piece:
    left: float
    top: float
    right: float
    low: float
    text: str

    @property
    def middle(self) -> float:
        return (self.top + self.low) / 2


def _middle(values: Iterable[float]) -> float:
    values = sorted(values)
    return values[len(values) // 2]


def _gaps(spans: Iterable[tuple[float, float]]) -> list[tuple[float, float, float]]:
    """What no span covers, widest first: width, start, end."""
    found, end = [], None
    for start, stop in sorted(spans):
        if end is not None and start > end:
            found.append((start - end, end, start))
        end = stop if end is None else max(end, stop)
    return sorted(found, reverse=True)


def _lines(pieces: list[_Piece], size: float) -> list[list[_Piece]]:
    lines: list[list[_Piece]] = []
    for piece in sorted(pieces, key=lambda piece: piece.left):
        near = min(lines, key=lambda line: abs(line[-1].middle - piece.middle), default=None)
        if near and abs(near[-1].middle - piece.middle) < .6 * size:
            near.append(piece)
        else:
            lines.append([piece])
    return sorted(lines, key=lambda line: sum(piece.middle for piece in line) / len(line))


def _straight(pieces: list[_Piece], size: float) -> list[_Piece]:
    """The page turned back when it lay askew, or the white between two columns is not straight."""
    leans = [(line[-1].middle - line[0].middle) / (line[-1].left - line[0].left)
             for line in _lines(pieces, size) if line[-1].left - line[0].left > 15 * size]
    if len(leans) < _LEAN:
        return pieces
    lean = _middle(leans)
    return [_Piece(p.left + lean * p.top, p.top - lean * p.left, p.right + lean * p.top, p.low - lean * p.left, p.text) for p in pieces]


def _is_column(pieces: list[_Piece], size: float) -> bool:
    lines = len(_lines(pieces, size))  # the cells of a table are shorter
    return lines >= 4 and sum(len(piece.text) for piece in pieces) >= 18 * lines


def _blocks(pieces: list[_Piece], size: float) -> list[list[_Piece]]:
    for width, start, end in _gaps((p.left, p.right) for p in pieces):
        if width < size:
            break
        sides = [p for p in pieces if p.right <= start], [p for p in pieces if p.left >= end]
        if all(_is_column(side, size) for side in sides):
            return _blocks(sides[0], size) + _blocks(sides[1], size)
    white = _gaps((p.top, p.low) for p in pieces)
    for height, start, end in white[:1]:
        if height > max(.75 * size, 1.5 * _middle(gap[0] for gap in white) if len(white) > 2 else 0):
            return _blocks([p for p in pieces if p.low <= start], size) + _blocks([p for p in pieces if p.top >= end], size)
    return [pieces]


def _write(line: list[_Piece]) -> str:
    text = line[0].text
    for piece in line[1:]:
        text += " " * (not (_EAST.match(text[-1]) and _EAST.match(piece.text))) + piece.text
    return text


def read_scan(items) -> str:
    """The text of a page from its pieces: columns one after the other, a line on a line."""
    pieces = [_Piece(i.x, i.y, i.x + i.width, i.y + i.height, i.text.strip()) for i in items if i.text.strip()]
    if not pieces:
        return ""
    size = _middle(p.low - p.top for p in pieces)
    out = []
    for block in _blocks(_straight(pieces, size), size):
        lines = _lines(block, size)
        left, right = min(line[0].left for line in lines), max(line[-1].right for line in lines)
        text, before = "", None
        for line in lines:
            if before:  # a new paragraph: the line above ends early, or this one starts further in
                early = before[-1].right < right - .12 * (right - left)
                further = line[0].left - left > 1.2 * size and before[0].left - left < .8 * size
                text += "\n\n" if (early or further) and not text.endswith("-") else "\n"
            text, before = text + _write(line), line
        out.append(text)
    return re.sub(r"(?<=[^\W\d_])-\n([a-z]\S*)( ?)", lambda m: m[1] + "\n" * bool(m[2]), "\n\n".join(out)).strip()  # a word cut in two
