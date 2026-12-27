"""Put a page's pictures back into its Markdown, where they stood in the text.

Only pictures inside the text that was read are placed: each one is anchored by the
words just before it (or, at the top of a section, just after it), and a picture
whose words are not in the Markdown is left out with the menu, footer or sidebar it
came from. A picture with alt="" is left out, because the HTML standard uses that for decoration;
one with no alt attribute at all is kept, with its caption or title when it has one.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from lxml import html as lxml_html

MAX_IMAGES = 200
_ANCHOR = 60  # letters and digits of context used to find a picture's place
_MIN_ANCHOR = 16
_SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "math"}
_CHROME = {"nav", "header", "footer", "aside", "form", "button"}
_DECOR = re.compile(r"(?:^|[-_\s])(?:logo|avatar|icon|sprite|badge|emoji|spinner|loader|"
                    r"tracking|pixel|spacer|advert|ads?|banner)(?:$|[-_\s])", re.I)
_WORD = re.compile(r"\w", re.UNICODE)
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")


def _letters(text: str) -> tuple[str, list[int]]:
    """Lower-case letters and digits of text, and where each one came from."""
    chars, where = [], []
    for i, c in enumerate(text):
        if _WORD.match(c) and c != "_":
            chars.append(c.lower())
            where.append(i)
    return "".join(chars), where


def _source(img) -> str:
    for attr in ("src", "data-src", "data-original", "data-lazy-src"):
        value = (img.get(attr) or "").strip()
        if value and not value.startswith("data:"):
            return value
    srcset = (img.get("srcset") or img.get("data-srcset") or "").strip()
    if srcset:
        first = srcset.split(",")[0].strip().split(" ")[0]
        if first and not first.startswith("data:"):
            return first
    return ""


def _small(img) -> bool:
    for attr in ("width", "height"):
        m = re.match(r"\s*(\d+)\s*(px)?\s*$", img.get(attr) or "")
        if m and int(m.group(1)) < 48:
            return True
    return False


def _caption(img) -> str:
    for el in img.iterancestors():
        if el.tag == "figure":
            cap = el.find(".//figcaption")
            if cap is not None:
                return " ".join(cap.text_content().split())
            return ""
    return ""


def _decorative(img) -> bool:
    if img.get("aria-hidden") == "true" or img.get("role") in ("presentation", "none"):
        return True
    for el in [img, *img.iterancestors()]:
        if not isinstance(el.tag, str):
            continue
        if el.tag in _CHROME or el.get("role") in ("navigation", "banner", "contentinfo"):
            return True
        if _DECOR.search(" ".join((el.get("class") or "", el.get("id") or ""))) and el.tag in ("img", "a", "span", "div", "picture"):
            # only the picture or its close wrapper; a page-wide "ads" class says nothing
            if el is img or len(el.text_content()) < 200:
                return True
    return False


def _collect(html: str, base_url: str | None) -> list[dict]:
    """Pictures in page order, with the text before and after each."""
    try:
        root = lxml_html.fromstring(html)
    except Exception:
        return []
    found: list[dict] = []
    text: list[str] = []
    pending: list[dict] = []  # pictures still waiting for the text after them

    def add_text(s: str | None) -> None:
        if s and s.strip():
            text.append(s)
            for item in pending:
                item["after"] += " " + s
            pending[:] = [p for p in pending if len(_letters(p["after"])[0]) < _ANCHOR]

    def walk(el) -> None:
        if not isinstance(el.tag, str) or el.tag in _SKIP_TAGS:
            add_text(el.tail)
            return
        if el.tag == "img":
            item = _picture(el, base_url, "".join(text[-40:]))
            if item:
                found.append(item)
                pending.append(item)
        else:
            add_text(el.text)
            for child in el:
                walk(child)
        add_text(el.tail)

    body = root.find(".//body")
    walk(body if body is not None else root)
    return found[:MAX_IMAGES * 2]


def _picture(img, base_url: str | None, before: str) -> dict | None:
    src = _source(img)
    if not src or _small(img) or _decorative(img):
        return None
    alt = img.get("alt")
    words = " ".join((alt or "").split()) or _caption(img) or " ".join((img.get("title") or "").split())
    if not words and alt is not None:
        return None  # alt="" marks decoration; a missing alt only means nobody described it
    url = urljoin(base_url or "", src)
    if urlsplit(url).scheme not in ("http", "https"):
        return None
    words = words.replace("[", "(").replace("]", ")")[:300]
    return {"url": url.replace(" ", "%20").replace(")", "%29").replace("(", "%28"),
            "alt": words, "before": before, "after": ""}


def _blocks(md: str) -> list[tuple[int, int]]:
    """Spans of fenced code, where a picture must not go."""
    spans, start, fence, pos = [], 0, "", 0
    for line in md.split("\n"):
        m = _FENCE.match(line)
        if fence:
            if m and m.group(1).startswith(fence) and not line.strip().strip(fence[0]):
                spans.append((start, pos + len(line)))
                fence = ""
        elif m and not (m.group(1)[0] == "`" and "`" in line[m.end():]):
            fence, start = m.group(1), pos
        pos += len(line) + 1
    if fence:
        spans.append((start, len(md)))
    return spans


def _paragraph_end(md: str, i: int, fences: list[tuple[int, int]]) -> int:
    for a, b in fences:
        if a <= i <= b:
            i = b
    end = md.find("\n\n", i)
    while end >= 0 and any(a <= end < b for a, b in fences):
        end = md.find("\n\n", end + 2)
    return len(md) if end < 0 else end


def _paragraph_start(md: str, i: int, fences: list[tuple[int, int]]) -> int:
    for a, b in fences:
        if a <= i <= b:
            i = a
    start = md.rfind("\n\n", 0, i)
    return 0 if start < 0 else start + 2


def place_images(md: str, html: str, base_url: str | None = None) -> tuple[str, int]:
    """md with ![words](address) lines added where the page's pictures were, and how many."""
    pictures = _collect(html, base_url)
    if not pictures or not md.strip():
        return md, 0
    letters, where = _letters(md)
    fences = _blocks(md)
    inserts: list[tuple[int, str, bool]] = []  # (position, line, goes before the paragraph)
    seen: set = set()  # addresses, and (place, words) pairs
    cursor = 0  # letters position: pictures keep their page order
    for pic in pictures:
        if pic["url"] in seen or len(inserts) >= MAX_IMAGES:
            continue
        before = _letters(pic["before"])[0][-_ANCHOR:]
        after = _letters(pic["after"])[0][:_ANCHOR]
        spot = None
        for size in (len(before), 40, 24, _MIN_ANCHOR):
            probe = before[-size:] if size <= len(before) else ""
            if len(probe) < _MIN_ANCHOR:
                continue
            hit = letters.find(probe, cursor)
            if hit >= 0:
                end_letter = hit + len(probe) - 1
                spot = (_paragraph_end(md, where[end_letter], fences), False, end_letter + 1)
                break
        if spot is None:
            for size in (len(after), 40, 24, _MIN_ANCHOR):
                probe = after[:size] if size <= len(after) else ""
                if len(probe) < _MIN_ANCHOR:
                    continue
                hit = letters.find(probe, cursor)
                if hit >= 0:
                    spot = (_paragraph_start(md, where[hit], fences), True, hit)
                    break
        if spot is None:
            continue  # its text is not in what was read: menu, sidebar, footer, ad
        position, first, cursor = spot
        if pic["alt"] and (position, pic["alt"]) in seen:
            continue  # the same picture in another size, e.g. for phones
        seen.add(pic["url"])
        seen.add((position, pic["alt"]))
        inserts.append((position, f"![{pic['alt']}]({pic['url']})", first))
    if not inserts:
        return md, 0
    out, last = [], 0
    for position, line, first in sorted(inserts, key=lambda t: t[0]):
        out.append(md[last:position])
        out.append(line + "\n\n" if first else "\n\n" + line)
        last = position
    out.append(md[last:])
    return re.sub(r"\n{3,}", "\n\n", "".join(out)), len(inserts)
