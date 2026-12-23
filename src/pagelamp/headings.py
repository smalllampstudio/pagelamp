"""Put back section headings that the article extractor dropped.

trafilatura loses headings in two common cases: a heading that holds a link to itself looks
like a block of links, and on a page whose main block it cannot find it collects paragraphs
without their headings. The text it chose stays as it is. A heading is only added, on lines of
its own, in front of the text that follows it on the page. A line that already holds just the
heading's words is marked as a heading.
"""

from __future__ import annotations

import bisect
import re
from collections import defaultdict
from typing import NamedTuple

from .codeblocks import _XML
from .hidden import looks_like_instruction, strip_invisible
from .rescue import _hidden

_NOT_SHOWN = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.I)
_SHARE = re.compile(r"(?:share|sharethis(?:post|article|story|page)?|shareallsharing.*)$")  # above a row of icons
_HAS_HEADING = re.compile(r"<h[2-6][\s>]", re.I)
_LEVELS = {f"h{n}": n for n in range(1, 7)}
_SKIP = {"script", "style", "noscript", "template", "svg", "head", "button", "select", "nav", "footer"}
# In these a heading is a card title, a menu entry or a cell, not the start of a section.
_NOT_SECTIONS = {"li", "table", "a", "aside", "figure", "header"}
_BLOCKS = {"address", "article", "aside", "blockquote", "body", "dd", "details", "div", "dl", "dt",
           "figcaption", "figure", "form", "header", "li", "main", "ol", "p", "pre", "section",
           "summary", "table", "tbody", "td", "th", "thead", "tr", "ul"}
_TARGET = re.compile(r"(?<=\])\((?:[^()\n]|\([^()\n]{0,500}\)){0,2000}\)")
_FENCE = re.compile(r"\s*`{3,}\s*([\w+#.-]*)\s*$")  # "```" or "```python"
_ENOUGH = 12  # characters of following text needed to place a heading
_PROBE = 40   # characters compared; more when the same words open several sections
_LONG_PROBE = 160
_MAX_WORK = 5_000_000_000  # headings times characters; real pages stay far below
_PLAIN = re.compile(r"[`*_\"'(\w]")  # the first character of a line that is only text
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


class _Block(NamedTuple):
    text: str
    beside: bool  # it stands beside the text: a caption, a table, a note
    kind: str  # "pre", "code" when it starts with inline code, "li" or ""


def _sections(doc) -> list[tuple[int, str, list[_Block]]]:
    """(level, title, first blocks of following text) for every heading, in page order. A
    heading that cannot be used has an empty title; it still ends the section before it."""
    out: list[tuple[int, str, list[_Block]]] = []
    blocks: list[_Block] = []
    parts: list[str] = []
    kind = ""

    def add(text, tag):
        nonlocal kind
        if text and not kind and _key(text):
            kind = tag if tag in ("pre", "code", "li") else "text"
        parts.append(text or "")

    def close(beside):
        nonlocal kind
        if parts and len(blocks) < _KEPT_BLOCKS:
            text = "".join(parts)
            if _key(text):
                blocks.append(_Block(text, beside, kind))
        parts.clear()
        kind = ""

    # An explicit stack, as pages can be nested thousands deep.
    stack: list[tuple] = [("open", doc, True, False, False)]
    while stack:
        step, el, usable, beside, pre = stack.pop()
        if step == "end":
            close(beside)
            continue
        if step == "tail":
            add(el.tail, "pre" if pre else getattr(el.getparent(), "tag", ""))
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
        pre = pre or el.tag == "pre"
        inner = beside or el.tag in _BESIDE or el.get("role") in _BESIDE_ROLES \
            or bool(_BESIDE_CLASS.search(el.get("class") or ""))
        if el.tag in _BLOCKS or el.tag in _LEVELS or el.tag == "br":
            close(beside)
            stack.append(("end", el, usable, inner, pre))
        add(el.text, "pre" if pre else el.tag)
        usable = usable and el.tag not in _NOT_SECTIONS
        for child in reversed(el):
            stack.append(("tail", child, usable, inner, pre))
            stack.append(("open", child, usable, inner, pre))
    close(False)
    return out


class _Text:
    """The Markdown as one run of letters and digits, with the places where lines start."""

    def __init__(self, md: str):
        self.lines = md.split("\n")
        self.keys = [_key(_TARGET.sub("", line)) for line in self.lines]
        self.starts, self.numbers = [], []
        self.in_code: set[int] = set()  # lines between two fences
        at, fence = 0, None
        for i, key in enumerate(self.keys):
            if _FENCE.match(self.lines[i]):
                if fence is not None:
                    self.in_code.update(range(fence, i))
                fence = i if fence is None else None
            if key and _FENCE.match(self.lines[i]):
                key = self.keys[i] = ""  # "```python" is not text of the page
            if key:
                self.starts.append(at)
                self.numbers.append(i)
                at += len(key)
        self.all = "".join(self.keys)

    def find(self, block: str, seen: dict[str, set[str]]) -> int | None:
        """Where the block stands in the text: an offset, -1 when absent, None when unclear.
        seen has the titles of the sections with a block that starts with the same words."""
        key = _key(block)[:_LONG_PROBE]
        if len(key) < _ENOUGH:
            return None if key and key in self.all else -1
        for size in (_PROBE, _LONG_PROBE):
            at = self.all.find(key[:size])
            if at < 0:
                return -1
            if len(seen[key[:size]]) < 2 and self.all.find(key[:size], at + 1) < 0:
                return at
        return None

    def before(self, line: int) -> int | None:
        """The line of text above this one."""
        n = bisect.bisect_left(self.numbers, line)
        return self.numbers[n - 1] if n else None

    def block_above(self, line: int, block: str) -> int | None:
        """The line where this text starts, if it stands right above the line."""
        key, at = "", self.before(line)
        while at is not None and len(key) < len(block):
            key = self.keys[at] + key
            if key == block:
                return at
            at = self.before(at)
        return None

    def heading_above(self, line: int, title: str, titles: set[str]) -> int | None:
        """The line where this very heading already stands above the line, or None. It can be
        spread over several lines or cut short. titles are all those of the page."""
        key, at = "", self.before(line)
        for step in range(6):
            if at is None:
                return None
            if at in self.in_code:
                return None
            key = self.keys[at] + key
            if key == title:
                return at
            if self.lines[at].startswith("#"):
                numbered = step == 0 and key.endswith(title)
                cut = len(key) >= _ENOUGH and title.startswith(key) and key not in titles
                return at if numbered or cut else None
            at = self.before(at)
        return None

    def line_at(self, offset: int) -> int | None:
        """The line that starts at this offset."""
        n = bisect.bisect_left(self.starts, offset)
        return self.numbers[n] if n < len(self.starts) and self.starts[n] == offset else None

    def _is_block(self, i: int, key: str) -> bool:
        """True when the fence above line i opens a block that holds exactly this code. A bare
        "```" can also end the block before, with this code left outside any block."""
        before = self.lines[i - 2] if i > 1 else ""
        if before and not _FENCE.match(before):
            return False
        code = ""
        for j in range(i, len(self.lines)):
            if _FENCE.match(self.lines[j]):
                return code == key
            code += self.keys[j]
            if len(code) > len(key):
                return False
        return False

    def front(self, i: int, kind: str, key: str) -> int | None:
        """Where a heading can stand in front of this line, or None. Only the line above is
        looked at: the fences of a whole page do not always pair up."""
        if i and self.lines[i - 1].strip() in ("-", "*"):
            i -= 1  # a bullet that stands alone above its text
        line, above = self.lines[i], self.lines[i - 1] if i else ""
        fence = _FENCE.match(above)
        if fence and (fence[1] or kind == "pre" and self._is_block(i, key)):
            return i - 1  # the first line of a code block
        if fence and kind == "code" or kind == "pre" and above.strip():
            return None
        if line[:1] in " \t#" or above.rstrip().endswith("```") and not fence:
            return None
        if any(line.startswith(c) and above.lstrip().startswith(c) for c in "|>"):
            return None
        return i


def _first_line(text: _Text, blocks: list[_Block], seen: dict[str, set[str]]):
    """The line where a section's text starts, the block found there and the short ones before it.

    The heading belongs to the first text after it. When that text was left out, the section
    was too, and what comes later is not about this heading."""
    place, last, short = -1, None, []
    for block in blocks:
        if len(_key(block.text)) < _ENOUGH:
            short.append((_key(block.text), block.kind))
            continue
        last = block
        place = text.find(block.text, seen)
        if place is None:  # the same words come again elsewhere; what follows can tell the place
            short.append((_key(block.text), block.kind))
        elif place >= 0 or not block.beside:
            break
    return (text.line_at(place) if place is not None and place >= 0 else None), last, short


def _longest_rise(lines: list[int | None]) -> set[int]:
    """The sections that stand in the text in the order of the page. A menu entry can also match
    a word far down; counting it would leave no place for the headings in between."""
    tops: list[int] = []  # the lowest last line of a run of each length
    at: list[int] = []
    before: list[int | None] = [None] * len(lines)
    for i, line in enumerate(lines):
        if line is None:
            continue
        n = bisect.bisect_left(tops, line)
        if tops[n:n + 1] == [line]:
            continue  # two headings in front of the same text: the first one keeps it
        before[i] = at[n - 1] if n else None
        tops[n:n + 1], at[n:n + 1] = [line], [i]
    kept, i = set(), at[-1] if at else None
    while i is not None:
        kept.add(i)
        i = before[i]
    return kept


def restore_headings(md: str, html: str) -> str:
    """The Markdown with the page's dropped h2-h6 headings back in their places."""
    if not md.strip() or not _HAS_HEADING.search(html):
        return md
    import lxml.html

    try:
        doc = lxml.html.fromstring(_XML.sub("", html))
    except Exception:
        return md
    text = _Text(md)
    sections = _sections(doc)
    if len(sections) * len(text.all) > _MAX_WORK:
        return md
    seen: dict[str, set[str]] = defaultdict(set)
    for _, title, blocks in sections:
        for block in blocks:
            key = _key(block.text)
            seen[key[:_PROBE]].add(title)
            seen[key[:_LONG_PROBE]].add(title)
    titles = {_key(title) for _, title, _ in sections}
    insert: dict[int, list[str]] = {}
    promoted: dict[int, int] = {}
    waiting: list[tuple[int, str]] = []  # headings above this one that have no text of their own
    last = -1
    ends = [_first_line(text, blocks, seen)[0] if title else None for _, title, blocks in sections]
    in_order = _longest_rise(ends)
    for n_section, (level, title, blocks) in enumerate(sections):
        waiting = [w for w in waiting if w[0] < level]
        if not title:
            continue
        end, block, short = _first_line(text, blocks, seen)
        if block is None:
            if not blocks:
                waiting.append((level, title))
            continue
        if sum(kind == "li" and key not in text.all for key, kind in short) > 1:
            continue  # a list of short items was left out, and it was the section
        if end is None or n_section not in in_order:
            waiting = []
            continue
        line, kind, key = end, block.kind, _key(block.text)
        joined, unsure = "", False
        for label, short_kind in reversed(short):  # a term or label that stands between the two
            unsure = unsure or not joined and len(label) >= _ENOUGH
            joined = label + joined  # two names of one option share a line
            above = text.block_above(line, joined)
            if above is not None and above > last:
                line, kind, key, joined, unsure = above, short_kind, joined, "", False
        if unsure:
            line = None  # those words are not where the page has them, so the place is not sure
        line = text.front(line, kind, key) if line is not None else None
        if line is None:
            waiting = []
            continue
        above = text.heading_above(line, _key(title), titles)
        if above is not None:
            # This one is there. Those above it go in front of it.
            new, where = waiting if above > last else [], above
            if above > last and text.keys[above] == _key(title) and _PLAIN.match(text.lines[above]):
                promoted[above] = level  # it is there as a plain line, often as inline code
        else:
            new, where = [*waiting, (level, title)], line
        kept = {text.keys[i] for i in range(last + 1, line) if i not in text.in_code}
        for n, t in new:
            if _key(t) not in kept:
                insert.setdefault(where, []).append(
                    "#" * n + " " + re.sub(r"([\\`*<\[\]])", r"\\\1", t))
        waiting, last = [], end
    if not insert and not promoted:
        return md
    out: list[str] = []
    for i, line in enumerate(text.lines):
        for heading in insert.get(i, ()):
            if out and out[-1].strip():
                out.append("")
            out += [heading, ""]
        out.append("#" * promoted[i] + " " + line if i in promoted else line)
    return "\n".join(out)
