"""Parts that a page holds twice in a row.

Many pages keep one copy of a part for phones and one for wide screens, and sliders repeat their slides to run in a
circle. The reader sees one of them; the text would say everything twice. Only a part that comes again right after
itself, word for word and with the same links, is dropped."""
from __future__ import annotations

import re

LEAST_WORDS = 12  # different words; opening hours and a chorus say the same few again and mean it
LEAST_ALONE = 20  # for one paragraph alone, which can be the caption of the next picture
NEAREST = 8  # earlier places of the same paragraph that are compared
MOST_BLOCKS = 80  # the longest part that is looked for
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})", re.M)
_DRESS = re.compile(r"^#{1,6} +|\*\*|(?<!\w)\*|\*(?!\w)")
_WORDS = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]|[^\W\u3040-\u30ff\u3400-\u9fff]+")


def _blocks(text: str) -> list[str]:
    """The text's paragraphs; a block of code is one, with its empty lines."""
    out: list[str] = []
    mark = ""
    for block in text.split("\n\n"):
        if mark:
            out[-1] += "\n\n" + block
        else:
            out.append(block)
        for fence in _FENCE.findall(block):
            if not mark:
                mark = fence
            elif fence[0] == mark[0] and len(fence) >= len(mark):
                mark = ""
    return out


def _is_verse(block: str) -> bool:
    lines = block.split("\n")
    return len(lines) > 2 and not re.match(r"\s*(?:[-*+|>]|\d+[.)])", lines[0]) and max(map(len, lines)) < 80


_TITLE = re.compile(r"(#{1,6}) +(.*)")


def no_empty_offers(text: str, is_offer) -> str:
    """The text without titles like "You may also like" that nothing follows: scripts fill those parts in."""
    blocks = _blocks(text)
    out = []
    for i, block in enumerate(blocks):
        title = _TITLE.fullmatch(block)
        if title and is_offer(title[2]):
            after = _TITLE.match(blocks[i + 1]) if i + 1 < len(blocks) else None
            if i + 1 == len(blocks) or after and len(after[1]) <= len(title[1]):
                continue
        out.append(block)
    return "\n\n".join(out)


def _words(block: str) -> list[str]:
    """The words of a paragraph without the addresses of its links; two Chinese or Japanese characters are about one."""
    found = _WORDS.findall(re.sub(r"\]\([^)\s]*\)", "]", block).lower())
    signs = [w for w in found if w >= "\u3040" and len(w) == 1]
    return [w for w in found if not (w >= "\u3040" and len(w) == 1)] + ["".join(signs[i:i + 2]) for i in range(0, len(signs), 2)]


def _says_enough(blocks: list[str], words: list[list[str]]) -> bool:
    if not all(words):
        return False
    if len(words) == 1:
        return len(words[0]) >= LEAST_ALONE
    return len({w for block in words for w in block}) >= LEAST_WORDS \
        and (any(_TITLE.match(b) for b in blocks) or max(map(len, words)) >= LEAST_WORDS)


def once(text: str) -> str:
    """The text without parts that repeat the part right before them."""
    blocks = _blocks(text)
    if len(blocks) < 2:
        return text
    keys = [_DRESS.sub("", b).strip() for b in blocks]
    ids: dict[str, int] = {}
    keyed = [ids.setdefault(k, len(ids)) for k in keys]
    if len(ids) == len(keyed):
        return text
    words = [[] if _FENCE.match(b) or b.startswith("    ") or _is_verse(b) else _words(k) for b, k in zip(blocks, keys)]
    seen: dict[int, list[int]] = {}
    out: list[int] = []  # numbers of the blocks that stay
    at = 0
    while at < len(blocks):
        size = 0
        for start in seen.get(keyed[at], [])[:-NEAREST - 1:-1]:  # the nearest copy first
            n = len(out) - start
            if n > MOST_BLOCKS:
                break
            if at + n <= len(blocks) and keyed[at:at + n] == [keyed[i] for i in out[start:]] \
                    and _says_enough([*blocks[at:at + n], *(blocks[i] for i in out[start:])], words[at:at + n]):
                size = n
                break
        if size:
            for place, i in enumerate(range(at, at + size), len(out) - size):
                if len(blocks[i]) > len(blocks[out[place]]):
                    out[place] = i  # the copy that is marked as a heading
            at += size
            continue
        seen.setdefault(keyed[at], []).append(len(out))
        out.append(at)
        at += 1
    return "\n\n".join(blocks[i] for i in out)
