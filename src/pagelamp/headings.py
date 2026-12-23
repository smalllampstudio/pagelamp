"""Put back section headings that the article extractor dropped.

trafilatura loses headings in two common cases: a heading that holds a link to itself looks
like a block of links, and on a page whose main block it cannot find it collects paragraphs
without their headings. The text it chose stays exactly as it is. A heading is only added, on
lines of its own, in front of the text that follows it on the page.
"""

from __future__ import annotations

import bisect
import re

from .hidden import looks_like_instruction, strip_invisible
from .rescue import _hidden

_NOT_SHOWN = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.I)
_SHARE = re.compile(r"(?:share|sharethis(?:post|article|story|page)?)$")  # above a row of icons
_HAS_HEADING = re.compile(r"<h[2-6][\s>]", re.I)
_LEVELS = {f"h{n}": n for n in range(1, 7)}
_SKIP = {"script", "style", "noscript", "template", "svg", "head", "button", "select", "nav", "footer"}
# In these a heading is a card title, a menu entry or a cell, not the start of a section.
_NOT_SECTIONS = {"li", "table", "a", "aside", "figure", "header"}
_BLOCKS = {"address", "article", "aside", "blockquote", "body", "dd", "details", "div", "dl", "dt",
           "figcaption", "figure", "form", "header", "li", "main", "ol", "p", "pre", "section",
           "summary", "table", "tbody", "td", "th", "thead", "tr", "ul"}
_TARGET = re.compile(r"(?<=\])\((?:[^()\n]|\([^()\n]{0,500}\)){0,2000}\)")
_FENCE = re.compile(r"\s*(?:```|~~~)")
_ENOUGH = 12  # characters of following text needed to place a heading
_PROBE = 40   # characters compared; more when the same words open several sections
_LONG_PROBE = 160
_KEPT_BLOCKS = 6  # blocks of text after a heading that are looked at
# Captions, tables and boxed notes beside the text. The extractor often leaves them out while
# it keeps the section they stand in.
_BESIDE = {"figure", "aside", "table"}
_BESIDE_ROLES = {"note", "alert", "complementary"}
_BESIDE_CLASS = re.compile(r"(?:^|\s)(?:hatnote|rellink|thumb)(?:\s|$)")  # MediaWiki
# Small links that sites put inside headings, next to the title.
_SMALL_LINKS = {"toc", "top", "src", "source", "link", "permalink", "edit"}


def _key(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).lower()


def _skipped(el) -> bool:
    return (not isinstance(el.tag, str) or el.tag in _SKIP or _hidden(el)
            or el.get("hidden") is not None or _NOT_SHOWN.search(el.get("style") or "") is not None
            or "mw-editsection" in (el.get("class") or ""))


def _title(el) -> str:
    """The heading's words, without its permalink sign ("#", "¶") and edit links."""
    parts: list[str] = []
    whole = _key(el.text_content())

    def walk(node):
        if _skipped(node):
            return
        text = node.text_content()
        if node.tag == "a" and (not _key(text) or _key(text) in _SMALL_LINKS and _key(text) != whole):
            return
        parts.append(node.text or "")
        for child in node:
            walk(child)
            parts.append(child.tail or "")

    walk(el)
    return " ".join(strip_invisible("".join(parts))[0].split())


def _links_away(el) -> bool:
    """True when the heading is mostly a link to another page: the title of a card or a post."""
    away = sum(len(_key(a.text_content())) for a in el.iter("a")
               if a.get("href") and not re.match(r"[^#]*#", a.get("href")))
    return away > 0.5 * len(_key(el.text_content()))


def _sections(doc) -> list[tuple[int, str, list[tuple[str, bool]]]]:
    """(level, title, first blocks of following text) for every heading, in page order. The
    flag of a block is True when it stands beside the text. A heading that cannot be used has
    an empty title; it still ends the section before it."""
    out: list[tuple[int, str, list[tuple[str, bool]]]] = []
    blocks: list[tuple[str, bool]] = []
    text = ""

    def close(beside):
        nonlocal text
        if _key(text) and len(blocks) < _KEPT_BLOCKS:
            blocks.append((text, beside))
        text = ""

    # An explicit stack, as pages can be nested thousands deep.
    stack: list[tuple] = [("open", doc, True, False)]
    while stack:
        step, el, usable, beside = stack.pop()
        if step == "end":
            close(beside)
            continue
        if step == "tail":
            text += el.tail or ""
            continue
        if _skipped(el):
            continue
        if el.tag in _LEVELS and not beside:
            close(beside)
            title = _title(el) if usable and el.tag != "h1" and not _links_away(el) else ""
            if not _key(title) or len(title) > 200 or _SHARE.match(_key(title)) \
                    or looks_like_instruction(title):
                title = ""
            blocks = []
            out.append((_LEVELS[el.tag], title, blocks))
            continue
        inner = beside or el.tag in _BESIDE or el.get("role") in _BESIDE_ROLES \
            or bool(_BESIDE_CLASS.search(el.get("class") or ""))
        if el.tag in _BLOCKS or el.tag in _LEVELS or el.tag == "br":
            close(beside)
            stack.append(("end", el, usable, inner))
        text += el.text or ""
        usable = usable and el.tag not in _NOT_SECTIONS
        for child in reversed(el):
            stack.append(("tail", child, usable, inner))
            stack.append(("open", child, usable, inner))
    close(False)
    return out


class _Text:
    """The Markdown as one run of letters and digits, with the places where lines start."""

    def __init__(self, md: str):
        self.lines = md.split("\n")
        self.keys = [_key(_TARGET.sub("", line)) for line in self.lines]
        self.starts, self.numbers = [], []
        at, inside, opened = 0, False, None
        self.fence: dict[int, int | None] = {}  # line -> its opening fence, or None
        for i, line in enumerate(self.lines):
            if _FENCE.match(line):
                inside, opened = not inside, i
                self.keys[i] = ""  # "```python" is not text of the page
            elif inside:
                self.fence[i] = opened
            if self.keys[i]:
                self.starts.append(at)
                self.numbers.append(i)
                at += len(self.keys[i])
        self.all = "".join(self.keys)

    def find(self, block: str) -> int | None:
        """Where the block stands in the text: an offset, -1 when absent, None when unclear."""
        key = _key(block)[:_LONG_PROBE]
        if len(key) < _ENOUGH:
            return None if key and key in self.all else -1
        for size in (_PROBE, _LONG_PROBE):
            at = self.all.find(key[:size])
            if at < 0:
                return -1
            if self.all.find(key[:size], at + 1) < 0:
                return at
        return None

    def line_at(self, offset: int) -> int | None:
        """The line that starts at this offset, if a heading can stand in front of it."""
        n = bisect.bisect_left(self.starts, offset)
        if n == len(self.starts) or self.starts[n] != offset:
            return None
        i = self.numbers[n]
        if i in self.fence:
            opener = self.fence[i]
            if any(self.keys[opener + 1:i]):
                return None  # in the middle of a code block
            i = opener
        line = self.lines[i]
        before = self.lines[i - 1].lstrip() if i else ""
        if line[:1] in " \t" or (line.startswith("|") and before.startswith("|")) \
                or (line.startswith(">") and before.startswith(">")):
            return None
        return i


def restore_headings(md: str, html: str) -> str:
    """The Markdown with the page's dropped h2-h6 headings back in their places."""
    if not md.strip() or not _HAS_HEADING.search(html):
        return md
    import lxml.html

    try:
        doc = lxml.html.fromstring(html)
    except Exception:
        return md
    text = _Text(md)
    insert: dict[int, list[str]] = {}
    waiting: list[tuple[int, str]] = []  # headings above this one whose own text is not there
    last = 0
    added: tuple[int, str] = (-1, "")
    for level, title, blocks in _sections(doc):
        waiting = [w for w in waiting if w[0] < level]
        if not title:
            continue
        # The heading belongs to the first text after it. When that text was left out, the
        # section was too, and what comes later is not about this heading.
        place, found = -1, False
        for block, beside in blocks:
            if len(_key(block)) < _ENOUGH:
                continue
            found = True
            place = text.find(block)
            if place != -1 or not beside:
                break
        if not found:
            if not blocks:
                waiting.append((level, title))
            continue
        line = text.line_at(place) if place is not None and place >= 0 else None
        if line is None or line < last:
            waiting = []
            continue
        between = [i for i in range(last, line) if text.keys[i]]
        above = next((i for i in range(line - 1, -1, -1) if text.keys[i]), None)
        if above is not None and text.keys[above].endswith(_key(title)):
            # This one is there. Those above it go in front of it.
            new, where = waiting if above >= last else [], above
        else:
            new, where = [*waiting, (level, title)], line
        kept = {text.keys[i] for i in between}
        for n, t in new:
            if _key(t) not in kept and added != (where, _key(t)):
                insert.setdefault(where, []).append(
                    "#" * n + " " + re.sub(r"([\\`*<\[\]])", r"\\\1", t))
                added = where, _key(t)
        waiting, last = [], line
    if not insert:
        return md
    out: list[str] = []
    for i, line in enumerate(text.lines):
        for heading in insert.get(i, ()):
            if out and out[-1].strip():
                out.append("")
            out += [heading, ""]
        out.append(line)
    return "\n".join(out)
