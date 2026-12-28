"""Pictures of a page in the Markdown, when they are asked for.

The page is read twice: as always, which gives the text, and once more with a mark in the place of
every picture. The marks next to a line of the text go into it as ![description](address). So the
words are the same as without pictures, and pictures of menus and side columns stay out."""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from urllib.parse import quote, urljoin

import lxml.html

from .hidden import looks_like_instruction

_SIGN = "\U0001013c"
_TAG = re.compile(r"""<img\b(?:[^>"']|"[^"]*"|'[^']*')*>""", re.I)
_FIGURE = re.compile(r"<(/?)figure\b", re.I)  # the article reader drops figures whole
_SOURCE = re.compile(r"</?source\b[^>]*>", re.I)  # the parser takes what follows for its content
_STAND_IN = re.compile(r"placeholder|spacer|blank|transparent|loading|lazy|1x1", re.I)
_LINKED = re.compile(f"(<a\\b[^<>]{{0,2000}}>)\\s*{_SIGN}(\\d+){_SIGN}\\s*</a>", re.I)
_MARK = re.compile(f"{_SIGN}(\\d+){_SIGN}")
_PICTURE = re.compile(r"!\[(?:[^\[\]\\\n]|\\.){0,2000}\]\([^()\s]{1,2000}\)")
_WORDS = re.compile(r"\b(?:emoji|math|tex|latex|mwe-math\S*)\b")  # a picture that stands for a sign or a formula; its description is written
_SMALL = 32  # pixels: icons, flags and pictures that only count visits
_MAX_ADDRESS = 2000


def _absolute(address: str, base: str) -> str:
    try:
        address = urljoin(base, address) if base else address
    except ValueError:
        return ""
    return re.sub(r"[\s()<>]", lambda m: "" if m[0] in "\r\n\t" else quote(m[0]), address)


def _address(el, base: str) -> str:
    """Where the picture is: pages that load pictures late have a stand-in in src."""
    sets = [(el.get(name) or "").split() for name in ("data-srcset", "srcset")]
    listed = [words[0].rstrip(",") for words in sets if words]  # an address may hold commas, but no spaces
    own = el.get("src") or ""
    late = [el.get(name) or "" for name in ("data-src", "data-lazy-src", "data-lazy", "data-original")]
    for found in (*late, *([*listed, own] if _STAND_IN.search(own.rsplit("/", 1)[-1]) else [own, *listed])):
        found = found.strip()
        if found and len(found) <= _MAX_ADDRESS and not re.match(r"(?:data|blob|about|javascript):", found, re.I):
            if found := _absolute(found, base):
                return found
    return ""


def _tag(html: str):
    try:
        return next((el for el in lxml.html.fragments_fromstring(html) if not isinstance(el, str)), None)
    except Exception:  # broken markup: no picture is worth losing the page
        return None


def _small(el) -> bool:
    return any(re.fullmatch(r"\s*\d{1,2}(?:px)?\s*", el.get(side) or "") and int(re.search(r"\d+", el.get(side))[0]) <= _SMALL
               for side in ("width", "height"))


def mark_images(html: str, base: str, figures: bool = False) -> tuple[str, list[str]]:
    """The page with marks for its pictures, and what each mark stands for. `figures`: leave the <figure> tags."""
    found: list[str] = []

    def mark(match) -> str:
        el = _tag(match[0])
        if el is None:
            return match[0]
        words = " ".join((el.get("alt") or "").split())
        sign = words and (len(words) <= 2 or _WORDS.search((el.get("class") or "").lower()))
        address = "" if sign or _small(el) else _address(el, base)
        if not address:
            return match[0]
        words = "" if looks_like_instruction(words) else re.sub(r"([\[\]\\|])", r"\\\1", words)
        found.append(f"![{words}]({address})")
        return f" {_SIGN}{len(found) - 1}{_SIGN} "

    def link(match) -> str:
        """The picture carries its link: a link without words is often left out as part of a menu."""
        el = _tag(match[1])
        to = "" if el is None else (el.get("href") or "").strip()
        if to and len(to) <= _MAX_ADDRESS and not re.match(r"(?:javascript|data):|#", to, re.I) and (to := _absolute(to, base)):
            found[int(match[2])] = f"[{found[int(match[2])]}]({to})"
        return f" {_SIGN}{match[2]}{_SIGN} "

    marked = _TAG.sub(mark, _SOURCE.sub("", html.replace(_SIGN, "")))
    marked = _LINKED.sub(link, marked)
    return (marked if figures else _FIGURE.sub(r"<\1div", marked), found) if found else (html, [])


def _key(line: str) -> str:
    return "".join(_MARK.sub("", line).split())


def _worded(line: str) -> bool:
    return bool(re.search(r"\w", re.sub(r"\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)", "", _MARK.sub("", line))))


def _in_code(lines: list[str]) -> list[bool]:
    code, fence = [False] * len(lines), ""
    for n, line in enumerate(lines):
        sign = re.match(r"\s*(`{3,}|~{3,})", line)
        if sign:
            fence = "" if fence and sign[1].startswith(fence) else fence or sign[1]
        code[n] = bool(fence)
    return code


def _put_between(lines: list[str], code: list[bool], extra: dict[int, list[str]], found: list[str]) -> str:
    """The text with pictures that stand alone, given by the line they follow."""
    # True: nothing can go behind this line, it is in a table or in code
    closed = [inside or line.startswith("|") and n + 1 < len(lines) and lines[n + 1].startswith("|")
              for n, (line, inside) in enumerate(zip(lines, code))]
    out, waiting = [], extra.get(-1, [])
    for n in range(-1, len(lines)):
        if n >= 0:
            out.append(lines[n])
            waiting = waiting + extra.get(n, [])
        if waiting and (n < 0 or not closed[n]):
            for line in waiting:
                out += [""] * bool(out and out[-1]) + [" ".join(mark[0] for mark in _MARK.finditer(line))]
            out += [""] * bool(n + 1 < len(lines) and lines[n + 1])
            waiting = []
    for line in waiting:  # behind code that is not closed
        out += ["", " ".join(mark[0] for mark in _MARK.finditer(line))]
    return put_images("\n".join(out), found).strip()


def add_pictures(text: str, marked: str, found: list[str]) -> str:
    """The text, with the pictures of its second reading at the same places."""
    lines, seen = text.split("\n"), marked.split("\n")
    keys = [_key(line) for line in lines]
    words = [m[0][2:].rpartition("](")[0] if (m := _PICTURE.search(picture)) else "" for picture in found]
    linked = [f"[{told}{picture[picture.rindex(']('):]}" if told and picture.startswith("[!") else told for told, picture in zip(words, found)]
    known = set(keys)

    def seen_key(line: str) -> str:
        """Without pictures, a link or a table cell with nothing but a picture shows its description."""
        for told in (linked, words):
            key = _key(_MARK.sub(lambda m: told[int(m[1])] if int(m[1]) < len(told) else "", line))
            if key and key in known:
                return key
        return _key(line) or _MARK.sub("", line) + _SIGN * bool(_MARK.search(line))  # only a picture: like no line of the text

    seen_keys = [seen_key(line) for line in seen]
    same: dict[int, int] = {}  # line of the second reading: line of the text
    for block in SequenceMatcher(None, keys, seen_keys, autojunk=len(keys) > 2000).get_matching_blocks():
        same.update((block.b + n, block.a + n) for n in range(block.size))
    own = {n for n, line in enumerate(seen) if _worded(line) or n in same and _MARK.search(line)}
    before, after = [None] * len(seen), [None] * len(seen)
    for order, into in ((range(len(seen)), before), (range(len(seen) - 1, -1, -1), after)):
        last = None
        for n in order:
            into[n] = last
            last = n if n in own else last

    code = _in_code(lines)
    extra: dict[int, list[str]] = {}  # pictures that stand alone, by the line of the text they follow
    for n, line in enumerate(seen):
        if not _MARK.search(line):
            continue
        if n in own:
            if n in same and not code[same[n]]:
                lines[same[n]] = line
        elif not own or before[n] in same:
            extra.setdefault(same[before[n]] if own else -1, []).append(line)
        elif after[n] in same:
            extra.setdefault(same[after[n]] - 1, []).append(line)
    return _put_between(lines, code, extra, found)


def add_from_whole(text: str, whole: str, found: list[str]) -> str:
    """The text, with pictures from the whole page, for when its second reading has none. A picture belongs
    to the text when it stands between two lines that follow each other there, alone or with its caption."""
    def key(line: str) -> str:  # footnotes and links are written another way there
        line = re.sub(r"<sup>.*?</sup>|\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)", "", _MARK.sub("", line))
        return "".join(re.findall(r"[^\W\d_]+", line))[:60]

    lines, seen = text.split("\n"), whole.split("\n")
    here = [(n, k) for n, line in enumerate(lines) if (k := key(line))]
    there = [(n, k) for n, line in enumerate(seen) if (k := key(line))]
    code = _in_code(seen)  # a picture there is a button to copy it
    extra: dict[int, list[str]] = {}
    last = None
    for block in SequenceMatcher(None, [k for _, k in here], [k for _, k in there], autojunk=len(here) > 2000).get_matching_blocks():
        for a, b in ((block.a + n, block.b + n) for n in range(block.size)):
            if last and last[0] + 1 == a:
                extra[here[a - 1][0]] = [seen[n] for n in range(there[last[1]][0], there[b][0]) if _MARK.search(seen[n]) and not code[n]]
            last = a, b
    return _put_between(lines, _in_code(lines), extra, found)


def lift_images(text: str) -> tuple[str, list[str]]:
    """Marks for the pictures of a Markdown text, so that only its links lose their addresses."""
    found: list[str] = []

    def mark(match) -> str:
        found.append(match[0])
        return f"{_SIGN}{len(found) - 1}{_SIGN}"

    return _PICTURE.sub(mark, text), found


def put_images(text: str, found: list[str]) -> str:
    return _MARK.sub(lambda m: found[int(m[1])] if int(m[1]) < len(found) else "", text)
