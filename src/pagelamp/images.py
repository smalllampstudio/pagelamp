"""Pictures of a page in the Markdown, when they are asked for.

A mark takes the place of every picture before the page is read. The marks that are still in the
text become ![description](address), so pictures of menus and side columns go with those parts."""
from __future__ import annotations

import re
from urllib.parse import urljoin

import lxml.html

from .hidden import looks_like_instruction

_SIGN = "\U0001013c"
_TAG = re.compile(r"""<img\b(?:[^>"']|"[^"]*"|'[^']*')*>""", re.I)
_FIGURE = re.compile(r"<(/?)figure\b", re.I)  # the article reader drops figures whole
_MARK = re.compile(f"{_SIGN}(\\d+){_SIGN}")
_PICTURE = re.compile(r"!\[(?:[^\[\]\\\n]|\\.){0,2000}\]\([^()\s]{1,2000}\)")
_WORDS = re.compile(r"\b(?:emoji|math|tex|latex|mwe-math\S*)\b")  # a picture that stands for a sign or a formula; its description is written
_SMALL = 32  # pixels: icons, flags and pictures that only count visits
_MAX_ADDRESS = 2000


def _address(el, base: str) -> str:
    """Where the picture is: pages that load pictures late have a stand-in in src."""
    sets = [el.get(name) or "" for name in ("data-srcset", "srcset")]
    names = ("data-src", "data-lazy-src", "data-original", "src")
    for found in (*(el.get(name) or "" for name in names), *(s.split(",")[0].split(" ")[0] for s in map(str.strip, sets))):
        found = found.strip()
        if found and len(found) <= _MAX_ADDRESS and not re.match(r"(?:data|blob|about|javascript):", found, re.I):
            try:
                found = urljoin(base, found) if base else found
            except ValueError:
                continue
            for sign, code in ((" ", "%20"), ("(", "%28"), (")", "%29"), ("<", "%3C"), (">", "%3E"), ("\n", ""), ("\t", "")):
                found = found.replace(sign, code)
            return found
    return ""


def _small(el) -> bool:
    return any(re.fullmatch(r"\s*\d{1,2}(?:px)?\s*", el.get(side) or "") and int(re.search(r"\d+", el.get(side))[0]) <= _SMALL
               for side in ("width", "height"))


def mark_images(html: str, base: str) -> tuple[str, list[str]]:
    """The page with marks for its pictures, and what each mark stands for."""
    found: list[str] = []

    def mark(match) -> str:
        el = lxml.html.fragment_fromstring(match[0])
        words = " ".join((el.get("alt") or "").split())
        sign = words and (len(words) <= 2 or _WORDS.search((el.get("class") or "").lower()))
        address = "" if sign or _small(el) else _address(el, base)
        if not address:
            return match[0]
        words = "" if looks_like_instruction(words) else re.sub(r"([\[\]\\])", r"\\\1", words)
        found.append(f"![{words}]({address})")
        return f" {_SIGN}{len(found) - 1}{_SIGN} "

    marked = _TAG.sub(mark, html.replace(_SIGN, ""))
    return (_FIGURE.sub(r"<\1div", marked), found) if found else (html, [])


def lift_images(text: str) -> tuple[str, list[str]]:
    """Marks for the pictures of a Markdown text, so that only its links lose their addresses."""
    found: list[str] = []

    def mark(match) -> str:
        found.append(match[0])
        return f"{_SIGN}{len(found) - 1}{_SIGN}"

    return _PICTURE.sub(mark, text), found


def put_images(text: str, found: list[str]) -> str:
    return _MARK.sub(lambda m: found[int(m[1])] if int(m[1]) < len(found) else "", text)
