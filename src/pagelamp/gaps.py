"""Put back paragraphs that the article reader lost in the middle of a text.

The article reader (trafilatura) is precise, and now and then it leaves out a paragraph that stands
between two others it kept: a boxed remark, a step of a recipe, a line in an unusual tag. regions.py
reads the same page part by part. What it has between two paragraphs that both readers have, and the
article lacks, goes back to its place.
"""
from __future__ import annotations

import html as _html
import re

MOST = 1_000_000  # characters of both readings together: comparing longer ones takes too long
LEAST = 80  # letters and digits of a paragraph that is put back
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)\s]*(?:\s+\"[^\"]*\")?\)")
_TAG = re.compile(r"</?[a-z][a-z0-9]*>")  # <u>, <sup>: the two readers do not agree on them
_FENCE = re.compile(r"^\s*(?:```|~~~)")
_NOTHING = re.compile(r"<iframe\b|(?:enable|disabled|turn on|requires) javascript", re.I)  # a player's code; for others than this reader
_TIMED = re.compile(r"\b\d{1,2}:\d\d\b")  # each entry of a log or a status page has one
_SENTENCE = re.compile(r"[.!?…。！？:;,、，]")


def _blocks(md: str) -> list[str]:
    """Paragraphs, with a code block in one piece."""
    out, now, fenced = [], [], False
    for line in md.split("\n"):
        if _FENCE.match(line):
            fenced = not fenced
        if line.strip() or fenced:
            now.append(line)
        elif now:
            out.append("\n".join(now))
            now = []
    return out + ["\n".join(now)] if now else out


def letters(block: str) -> str:
    """The letters and digits of a text, without the addresses of its links."""
    return re.sub(r"[\W_]+", "", _TAG.sub("", _LINK.sub(r"\1", block))).lower()


def _unlinked(block: str) -> int:
    return len(re.sub(r"[\W_]+", "", _LINK.sub("", block)))


def _holds(text: str, piece: str) -> bool:
    """Most of these letters are in the text, in pieces of 20."""
    if piece in text:
        return True
    pieces = [piece[n:n + 20] for n in range(0, max(len(piece) - 19, 1), 20)]
    return 2 * sum(part in text for part in pieces) > len(pieces)


def _fresh(block: str, have: str) -> str:
    """The lines of a paragraph or list that are not in the text yet."""
    lines = block.split("\n")
    if len(lines) < 2 or _FENCE.match(lines[0]):
        return block
    return "\n".join(line for line in lines if len(key := letters(line)) < 20 or key not in have)


def _same_again(block: str) -> bool:
    """A list that says one thing over and over: "Credit: the magazine" under each picture."""
    lines = [line.strip() for line in block.split("\n")]
    return len(lines) > 2 and 2 * len(set(lines)) <= len(lines)


def put_back(article: str, reading: str) -> str:
    """The article with the paragraphs that only the other reading has between two of its own."""
    if len(article) + len(reading) > MOST:
        return article
    have = letters(article)
    ours = _blocks(article)
    keys = [letters(b) for b in ours]
    found: list[tuple[int, list[str]]] = []  # after which block, what
    at, waiting = -1, []
    moved = False  # whether a heading of the article or the linked title of another story stood since the last common paragraph
    for block in _blocks(reading):
        key = letters(block)
        if not key:
            continue
        if block.startswith("#") and key not in keys and _unlinked(block) and block not in article:
            waiting.append(block)  # a lost heading goes in with what stands under it
            continue
        moved = moved or block.startswith("#")
        if _holds(have, key):
            here = next((n for n in range(max(at, 0), len(keys)) if len(key) >= 20 and
                         (key[:40] in keys[n] or len(keys[n]) >= 20 and keys[n][:40] in key)), None)
            if here is None and at + 1 < len(keys) and keys[at + 1] == key:
                # A short heading. A paragraph before one is often of another part, such as the author's.
                here = at + 1 if waiting and all(len(letters(entry)) < LEAST and entry[0] != "#" for entry in waiting) else None
            if here is None:
                continue
            if at >= 0 and here - at <= 1 and (waiting := _headed(waiting, "#" if here == at else block)):
                found.append((at, waiting))
            at, waiting, moved = here, [], False
        elif moved:
            continue  # it would stand above its heading
        elif len(key) >= LEAST and _unlinked(block) > 0.7 * len(key) and _SENTENCE.search(block) \
                and not block.startswith(("|", "#")) and not _same_again(block) and not _NOTHING.search(block):
            waiting.append(_fresh(block, have))
        elif 16 <= len(key) < LEAST and _TIMED.search(block) and _unlinked(block) == len(key) and "\n" not in block and block[0] not in "|#-*>":
            waiting.append(block)
    times = [block for _, blocks in found for block in blocks if len(letters(block)) < LEAST and block[0] != "#"]
    if len(times) < 3 or len(set(times)) < 3:  # one line with a date is the byline of a picture or another story
        found = [(after, kept) for after, blocks in found if (kept := _headed([b for b in blocks if b not in times], ""))]
    for after, blocks in reversed(found):
        ours[after:after + 2] = _whole([*ours[after:after + 1], *blocks, *ours[after + 1:after + 2]], blocks)
    return "\n\n".join(ours) if found else article


def _headed(blocks: list[str], following: str) -> list[str]:
    """The paragraphs that wait, without headings that have nothing under them; [] when there are only headings."""
    out: list[str] = []
    deep = len(following) - len(following.lstrip("#"))
    for block in reversed(blocks):
        level = len(block) - len(block.lstrip("#"))
        if not level or not deep or deep > level:
            out.append(block)
            deep = level
    return out[::-1] if any(b[0] != "#" for b in out) else []


def _whole(blocks: list[str], new: list[str]) -> list[str]:
    """These paragraphs without those that are the end or the beginning of a new one next to them: the
    article reader cuts some paragraphs at a link."""
    said = [letters(b) for b in new]
    return [b for b in blocks if b in new or b.startswith(("#", "`", "|")) or not (len(key := letters(b)) >= 20 and any(key in one for one in said))]


def fill_sections(text: str, reading: str) -> str:
    """The text with what the other reading has under headings that stand over nothing: the article reader takes
    a list of links or of short lines for a menu and leaves its heading."""
    ours, theirs = _blocks(text), _blocks(reading)
    level = [len(b) - len(b.lstrip("#")) if re.match(r"#{1,6} ", b) else 0 for b in ours]
    empty = [n for n in range(len(ours) - 1) if level[n] and 0 < level[n + 1] <= level[n]]
    if not empty or len(text) + len(reading) > MOST:
        return text
    have = letters(text)
    heads = [letters(b) if re.match(r"#{1,6} ", b) else "" for b in theirs]
    for n in reversed(empty):
        key = letters(ours[n])
        if len(key) < 3 or heads.count(key) != 1:
            continue
        at = heads.index(key)
        end = next((m for m in range(at + 1, len(theirs)) if heads[m]), len(theirs))
        # The same heading has to follow, or it is another part of the page.
        if end == len(theirs) or heads[end] != letters(ours[n + 1]):
            continue
        new = [b for b in theirs[at + 1:end] if letters(b) and not (len(letters(b)) >= 20 and _holds(have, letters(b)))]
        ours[n + 1:n + 1] = new
    return "\n\n".join(ours)


_SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script", re.I | re.S)
_DATA = re.compile(r"""\sdata-[\w-]+=(?:"([^"]{500,})"|'([^']{500,})')""")
_ROW = re.compile(r"(?m)^(?:\||[-*] |\d+\. |#)")
_QUOTED = re.compile(r'(?<!\\)"((?:[^"\\]|\\.){120,})"')


def told_by_scripts(html: str, text: str) -> bool:
    """The text has hardly a paragraph, and the data for the page's scripts has many: they write the text later."""
    if _unlinked(text) > 2000 or sum(size for line in text.split("\n") if (size := _unlinked(line)) >= 80) >= 300 \
            or len(_ROW.findall(text)) > 15:  # a table or a list is what such a page is for
        return False
    data = [found[2] for found in _SCRIPT.finditer(html) if "ld+json" not in found[1]]
    data += [_html.unescape(found[1] or found[2]) for found in _DATA.finditer(html)]
    count = 0
    for part in data:
        for found in _QUOTED.finditer(part):
            said = re.sub(r"\\u003c.*?\\u003e|<[^<>]*>|\\[nrt\"]", " ", found[1][:5000])
            words = said.split()
            count += len(words) >= 18 and sum(word[:1].isalpha() for word in words) > .8 * len(words) \
                and bool(re.search(r"[a-z][.!?](?:\s|$)", said)) and not re.search(r"[{};=]{2}|function|\dpx|rgba", said)
            if count >= 8:
                return True
    return False


def _said(value, out: list[str]) -> None:
    """The texts of steps, also of steps in sections."""
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, dict):
            _said(item.get("text") or item.get("itemListElement") or [], out)
        elif isinstance(item, str):
            out.append(item)


def stated(items: list[dict]) -> list[str]:
    """What the page tells programs it holds: the ingredients and steps of a recipe or a guide, the answers to questions."""
    out: list[str] = []
    for item in items:
        for key in ("recipeIngredient", "recipeInstructions", "step"):
            _said(item.get(key) or [], out)
        answer = item.get("acceptedAnswer")
        _said(answer if isinstance(answer, (dict, list)) else [], out)
    texts = (letters(re.sub(r"<[^<>]*>", " ", _html.unescape(text))) for text in out[:300])
    return [text for text in texts if len(text) >= 10]


def put_stated(text: str, reading: str, pieces: list[str]) -> str:
    """The text with the part of the other reading that holds what the page says it is about, when the
    text lacks most of that."""
    ours = letters(text)
    missing = [piece for piece in pieces if not _holds(ours, piece)] if len(text) + len(reading) <= MOST else []
    if not missing or 2 * len(missing) <= len(pieces):
        return text
    blocks = _blocks(reading)
    keys = [letters(b) for b in blocks]
    everything = "".join(keys)
    if 5 * sum(_holds(everything, piece) for piece in missing) < 3 * len(missing):
        return text
    # A step can be a line of a list, or several paragraphs.
    hits = [n for n, key in enumerate(keys) if len(key) >= 10 and any(piece[:40] in key or len(key) > 30 and key in piece for piece in missing)]
    if not hits:
        return text
    first, last = _with_heading(blocks, keys, set(map(letters, _blocks(text))), ours, hits[0]), hits[-1]
    new = [b for b, key in zip(blocks[first:last + 1], keys[first:last + 1]) if key and (len(key) < 20 or not _holds(ours, key))]
    return _inserted(text, ours, blocks, keys, [(first, new)])


def _with_heading(blocks: list[str], keys: list[str], have: set[str], ours: str, first: int) -> int:
    """Where the part begins that this paragraph is in: its heading, when that is near and not in the text.
    have: the paragraphs and headings of the text."""
    for n in range(first - 1, max(first - 5, -1), -1):
        if _holds(ours, keys[n]) and not blocks[n].startswith("#"):
            break
        if blocks[n].startswith("#"):
            return n + 1 if keys[n] in have else n
    return first


def _inserted(text: str, ours: str, blocks: list[str], keys: list[str], parts: list[tuple[int, list[str]]]) -> str:
    """The text with each part after the paragraph that stands before it in the other reading, which has these keys."""
    here = _blocks(text)
    places = [letters(b) for b in here]
    for first, new in reversed(parts):
        after = -1
        if first and blocks[first - 1].startswith("#") and places.count(keys[first - 1]) == 1:  # the heading is still there
            after = places.index(keys[first - 1])
        for n in range(first - 1, -1, -1) if after < 0 else ():
            if len(keys[n]) >= 20 and _holds(ours, keys[n]):
                after = next((m for m in range(len(places) - 1, -1, -1) if keys[n][:40] in places[m]), -1)
                if after >= 0:
                    break
        kept = _whole([*here[after:after + 1], *new, *here[after + 1:after + 2]], new) if after >= 0 else [*new, *here[:1]]
        here[max(after, 0):after + 2] = kept
        places[max(after, 0):after + 2] = ["" if b in new else letters(b) for b in kept]
    return "\n\n".join(here)


def _homes(doc) -> dict[str, tuple]:
    """Where each paragraph of the page stands: the two elements around it, by name and class, and its <article>."""
    out: dict[str, tuple] = {}
    for p in doc.iter("p", "li", "blockquote"):
        key = letters(p.text_content())
        if len(key) < 60:
            continue
        around = [(up.tag, up.get("class") or "") for up, _ in zip(p.iterancestors(), range(2))]
        if any(name for _, name in around):
            story = next(p.iterancestors("article"), None)
            out.setdefault(key[:40], (*around, None if story is None else id(story)))
    return out


def put_rest(text: str, reading: str, doc) -> str:
    """The text with the rest of an article that the site has in several boxes of one kind, one for each chapter:
    the article reader may keep the first box only. doc is the page, from lxml."""
    if len(text) + len(reading) > MOST:
        return text
    ours, blocks = letters(text), _blocks(reading)
    keys = [letters(b) for b in blocks]
    held = [len(key) >= 20 and _holds(ours, key) for key in keys]
    if not any(held) or not any(len(key) >= LEAST and not has for key, has in zip(keys, held)):
        return text
    homes = _homes(doc)
    kept: dict[tuple, int] = {}
    for key, has in zip(keys, held):
        home = homes.get(key[:40])
        if has and home:
            kept[home] = kept.get(home, 0) + len(key)
    enough = 0.3 * sum(kept.values())
    lost = [n for n, key in enumerate(keys) if not held[n] and len(key) >= LEAST and _unlinked(blocks[n]) >= 0.7 * len(key)
            and kept.get(homes.get(key[:40]), 0) >= max(enough, 1)]
    if sum(len(keys[n]) for n in lost) < 2 * LEAST:
        return text
    parts: list[tuple[int, list[str]]] = []
    have = set(map(letters, _blocks(text)))
    done = -1
    for n in lost:
        first = max(_with_heading(blocks, keys, have, ours, n), done + 1)
        between = blocks[done + 1:first] if parts and not any(held[done + 1:n]) else []
        if parts and not any(held[done + 1:n]):  # lists, tables and code between two lost paragraphs belong to them
            parts[-1][1].extend(b for b in [*between, *blocks[first:n]] if re.match(r"[#|`]|[-*] |\d+\. ", b))
        else:
            parts.append((first, [b for b in blocks[first:n] if b.startswith("#")]))
        parts[-1][1].append(blocks[n])
        done = n
    return _inserted(text, ours, blocks, keys, parts)


# What a site writes where the text stops, in the languages of the big newspapers.
_WALL = re.compile(
    r"\b(?:this (?:article|story|post|content|issue|episode|piece) is (?:only |exclusively )?(?:for|available (?:only )?(?:to|for)|exclusive to|reserved for)"
    r" (?:our |paid |paying |free )*(?:subscribers|members)"
    r"|(?:subscribe|sign ?up|log ?in|sign ?in|register|join|upgrade|create an? (?:free )?account)\b[^.!?]{0,40} to (?:continue|keep|finish) reading"
    r"|to (?:read|unlock) the (?:full|rest|complete|entire)\b[^.!?]{0,20} (?:article|story|post)[^.!?]{0,20}\b(?:subscribe|register|join|log ?in|sign ?in|sign ?up)"
    r"|(?:subscribe|register|log ?in|sign ?in|sign ?up|join|become an?)\b[^.!?]{0,40} to (?:read|unlock) (?:this|the (?:full|rest|complete|entire)|our full)"
    r"|(?:dieser|diesen) (?:artikel|text)\b[^.!?]{0,40}\b(?:nur für|mit) \w*(?:abonnent|abo\b|plus)"
    r"|(?:cet article|article|contenu) (?:est )?réservé (?:aux|à nos) abonnés"
    r"|(?:contenido|artículo|noticia) (?:exclusiv[oa]|sol[oa]) para (?:suscriptores|usuarios registrados)"
    r"|(?:contenuto|articolo) (?:è )?riservato agli abbonati)", re.I)
_OVER_IT = re.compile(r"modal|popup|pop-up|overlay|lightbox|dialog|tooltip|banner|comment", re.I)


def walled(doc) -> str:
    """The sentence with which the page says that the rest is for subscribers or members, or "".

    A window that opens over the page does not count: the whole text can be under it."""
    for el in doc.iter("p", "h1", "h2", "h3", "h4", "h5", "div", "span", "section", "a", "strong", "li"):
        own = " ".join([el.text or "", *(f"{child.text_content() if child.tag in _INLINE else ''} {child.tail or ''}" for child in el)]).split()
        if not 3 < len(own) < 60:
            continue
        found = _WALL.search(" ".join(own))
        if found and not any(up.get("hidden") is not None or up.tag in ("dialog", "aside", "script", "style", "noscript", "template", "blockquote")
                             or up.tag not in ("body", "html") and _OVER_IT.search(f"{up.get('class')} {up.get('id')}") for up in (el, *el.iterancestors())):
            return found[0]
    return ""


_INLINE = ("a", "b", "strong", "em", "i", "span", "u")
_GONE = re.compile(r"^\W*(?:(?:error|http)\W+)?404(?:\W*$|\s*[-–—|:·!.]|\s+(?:error|page|not|file)\b)"
                   r"|\b(?:page|resource|article|content|post|document|file)s? (?:(?:was|is|could|can) ?)?(?:not|n[o']t) (?:be )?found\b"
                   r"|\bpage (?:does ?n[o']t|does not|no longer) exists?\b|\bseite (?:wurde )?nicht gefunden\b|\bpage (?:introuvable|non trouvée)\b"
                   r"|\bpágina no encontrada\b|\bpagina non trovata\b", re.I)


def says_gone(title: str) -> bool:
    """Whether a page that came with the status of a good one calls itself "not found"."""
    title = title.strip()
    return len(title.split()) < 14 and bool(_GONE.search(title))


def only_frame_left(text: str, doc) -> bool:
    """Whether nearly all of the text is from the header, the footer or the menus of the page."""
    if not 0 < len(letters(text)) < 4000:
        return False
    frame = "".join(letters(el.text_content()) for el in doc.iter("footer", "header", "nav"))
    if doc.find(".//main") is not None and len(letters(" ".join(doc.find(".//main").itertext()))) > 2000:
        return False
    blocks = [key for key in map(letters, re.split(r"\n+", text)) if len(key) >= 8]
    inside = sum(len(key) for key in blocks if key in frame)
    return inside > 0.85 * sum(map(len, blocks)) > 0


def typed_code(html: str) -> str:
    """The page with the text of boxes that show code but cannot be written in as blocks of code."""
    def block(m: re.Match) -> str:
        return f"<pre{m[1]}><code>{m[2].strip(chr(10))}</code></pre>" if _LOCKED.search(m[1]) and _CODE_BOX.search(m[1]) and m[2].count("\n") > 1 else m[0]

    return _TYPED_IN.sub(block, html) if "<textarea" in html else html


_TYPED_IN = re.compile(r"<textarea\b([^<>]*)>([^<]*)</textarea>", re.I)
_LOCKED = re.compile(r"\breadonly\b", re.I)
_CODE_BOX = re.compile(r"(?:class|id)\s*=\s*[\"'][^\"']*(?:code|snippet|source)(?!.*embed)", re.I)  # not the box with which others can copy the article
_CLOSED_SCRIPT = re.compile(r"(<script\b[^<>]*?)\s*/>", re.I)


def open_scripts(html: str) -> str:
    """The page with "<script ... />" as browsers read it: such an element is not closed yet, so what follows is a script."""
    def is_open(m: re.Match) -> str:
        rest = html[m.end():m.end() + 2_000_000]
        ends, begins = rest.lower().find("</script"), rest.lower().find("<script")
        return m[1] + ">" if ends >= 0 and (begins < 0 or ends < begins) else m[0]

    return _CLOSED_SCRIPT.sub(is_open, html) if "/>" in html else html


def _deep(line: str) -> bool:
    return len(line) - len(line.lstrip(" ")) >= 8


def no_stray_indents(text: str) -> str:
    """Text whose lines are not code because of the white space in the page's source. Code in fences and lists stay."""
    if "        " not in text:
        return text
    out, fence, listed = [], False, False
    for line in text.split("\n"):
        if re.match(r"\s*(?:```|~~~)", line):
            fence = not fence
        elif not fence and line.strip():
            if re.match(r"\s*(?:[-*+]|\d+[.)])\s", line):
                listed = True
            elif not line.startswith(" "):
                listed = False
            elif not listed and _deep(line):
                line = line.lstrip(" ")
        elif not fence:
            line = ""
        out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out))
