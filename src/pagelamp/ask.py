"""Answer a question from the pages of a site, with the site's own words.

A site is not read whole. What it says about its pages (the file behind its search box, llms.txt,
its sitemap, the words of its links) shows which few fit the question; those are read like any other
page, and their passages are ranked together."""
from __future__ import annotations

import asyncio
import json
import math
import re
import time
from dataclasses import dataclass, field
from html import unescape
from urllib.parse import unquote, urljoin, urlsplit

from .core import MODES, PLAIN, Page, Reader, Want, _check_question, _check_words, _join, _normalise, _without_copies, drop_link_targets, markdown_links
from .hidden import strip_invisible
from .passages import _ASKING, Piece, asked, models, pick, rank_pages, show, sure, terms
from .site import _page_key, in_scope, scope_of, sitemap_urls

PAGES = 4  # pages read at first
MOST = 12  # and at most, when those do not answer and only titles tell which pages fit
OTHERS = 40  # pages to name that were not read and may fit: who asks knows from a title what a small model does not
TITLES = 120  # pages whose titles the model compares with the question
LISTS = 5  # further llms.txt files that an llms.txt may point to
ENOUGH = 6000  # characters of passages when the caller names no limit
LATE = 30  # seconds after which no further pages are asked for: programs do not wait much longer for a tool
CLEAR = 4.0  # a passage this good ends the search
FILE_BYTES = 12_000_000  # a search file or llms-full.txt may be this large


@dataclass(eq=False)
class Place:
    """A page of the site that has not been read yet."""

    url: str
    title: str = ""  # what the site calls it
    about: str = ""  # a description, or the headings in it
    text: str = ""  # its words, when the site gives them in one file
    found: int = 0  # its place among what the site's own search found, from 1


@dataclass
class Answer:
    question: str
    start: str
    pages: list[Page] = field(default_factory=list)  # with the passages of each as its text, the best page first
    answered: bool | None = None
    known: int = 0  # pages of the site that could have been read
    read: list[Page] = field(default_factory=list)  # the pages that were, whole
    others: list[Place] = field(default_factory=list)  # pages not read that may fit, when the answer is not clear
    error: str | None = None
    clear: bool = False  # whether a passage fits so well that no more pages were read

    def to_dict(self) -> dict:
        d = {"question": self.question, "start": self.start, "ok": self.error is None, "answered": self.answered, "clear": self.clear,
             "pages": [{"url": p.url, "title": p.title, "markdown": p.markdown, "passages": p.passages, "updated": p.updated,
                        "total_chars": p.total_chars, "hidden": p.hidden} for p in self.pages],
             "pages_read": [p.url for p in self.read], "pages_known": self.known,
             "other_pages": [{"url": p.url, "title": p.title} for p in self.others]}
        return d | ({"error": self.error} if self.error else {})


# ---- which pages there are ----

_LANGUAGE = re.compile(r"(?:ar|az|bg|bn|ca|cs|da|de|el|es|et|fa|fi|fil|fr|he|hi|hr|hu|hy|id|it|ja|jp|ka|kk|ko|kr|lt|lv|ms|nb|nl|no|pl|pt|ro|ru|sk|sl|sq|sr|sv|ta|te|th|tr|uk|ur|uz|vi|yo|zh)"
                       r"(?:[-_](?:[a-z]{2}|hans|hant|419))?", re.I)


def _languages(url: str) -> set[str]:
    return {p.lower() for p in urlsplit(url).path.split("/") if _LANGUAGE.fullmatch(p)}


def _from_address(url: str) -> str:
    """The words in the address of a page."""
    parts = urlsplit(url)
    path = re.sub(r"\.(?:html?|md|php|aspx?)$|/index(?:\.html?|\.md)?/?$", "", unquote(parts.path))
    return " ".join(w for w in re.split(r"[\W_]+", path + " " + unquote(parts.query)) if w and not re.fullmatch(r"\d{5,}|[0-9a-f]{16,}", w))


def from_sphinx(text: str, base: str) -> list[Place]:
    """searchindex.js: the titles, headings and words of every page, but not its text."""
    body = text[text.index("("):].strip().rstrip(";").strip()[1:-1]
    try:
        found = json.loads(body)
    except ValueError:  # older versions write the names without quotes
        found = json.loads(re.sub(r'"(?:\\.|[^"\\])*"|([{,])\s*([A-Za-z_$][\w$]*|\d+)\s*:',
                                  lambda m: m[0] if m[2] is None else f'{m[1]}"{m[2]}":', body))
    names = found["docnames"]
    said: list[list[str]] = [[] for _ in names]
    room = 40_000_000  # characters for all pages together
    heads: list[list[str]] = [[] for _ in names]
    for kind in ("terms", "titleterms"):
        for word, where in found.get(kind, {}).items():
            for n in where if isinstance(where, list) else [where]:
                if (room := room - len(word)) > 0:
                    said[n].append(word)
    for prefix, those in found.get("objects", {}).items():
        for entry in those if isinstance(those, list) else [[*v, k] if isinstance(v, list) else [v, k] for k, v in those.items()]:
            if isinstance(entry[0], int) and 0 <= entry[0] < len(names) and (room := room - len(prefix) - 20) > 0:
                said[entry[0]].append(f"{prefix}.{entry[-1]}")
    for title, where in found.get("alltitles", {}).items():
        for n, _ in where:
            heads[n].append(title)
    return [Place(_join(base, name + ".html"), re.sub(r"<[^<>]+>", "", unescape(title)), " · ".join(heads[n][:60]), " ".join(said[n]))
            for n, (name, title) in enumerate(zip(names, found["titles"]))]


def from_mkdocs(text: str, base: str) -> list[Place]:
    """search_index.json: the text of every section of every page."""
    return _by_page(((d["location"], unescape(re.sub(r"<[^<>]+>", "", d.get("title") or "")), unescape(re.sub(r"<[^<>]+>", " ", d.get("text") or "")))
                     for d in json.loads(text)["docs"]), base)


def _by_page(sections, base: str) -> list[Place]:
    """The pages, from the address, title and text of each of their sections."""
    pages: dict[str, tuple[Place, list[str], list[str]]] = {}
    for where, title, words in sections:
        address, _, part = where.partition("#")
        _, heads, texts = pages.setdefault(address, (Place(_join(base, address), title), [], []))
        if part:
            heads.append(title)
        texts.append(f"\n\n{title}\n{words}")
    for page, heads, texts in pages.values():
        page.about, page.text = "".join(head + " · " for head in heads), "".join(texts)
    return [page for page, _, _ in pages.values()]


def from_mdbook(text: str, base: str) -> list[Place]:
    """searchindex.js of an mdBook: the text of every section of every page."""
    body = text[text.index("JSON.parse('") + 12:text.rindex("')")] if "JSON.parse('" in text else ""
    found = json.loads(re.sub(r"\\(.)", r"\1", body) if body else text[text.index("{"):text.rindex("}") + 1])
    return _by_page(((found["doc_urls"][int(key)], d["title"], d["body"]) for key, d in found["index"]["documentStore"]["docs"].items()), base)


_SAID_AT = re.compile(r"^(?:<?(?:source|url|link)>?|canonical)\s*:\s*[\"'<]?((?:https?://|/)[^\s\"'>]+)", re.I | re.M)
_TITLED = re.compile(r"^(?:#\s+|title\s*:\s*)[\"']?([^\n]+?)[\"']?$", re.M)


def from_whole_text(text: str, base: str) -> list[Place]:
    """llms-full.txt: the pages one after the other, each with its address near its title."""
    marks = list(_SAID_AT.finditer(text))
    starts = []
    for n, m in enumerate(marks):
        floor = marks[n - 1].end() if n else 0
        before = text[max(floor, m.start() - 600):m.start()]
        head = list(_TITLED.finditer(before))
        after = None if head else _TITLED.search(text, m.end(), m.end() + 300)
        starts.append((m.start() - len(before) + head[-1].start() if head else m.start(), head[-1][1] if head else after[1] if after else "", m[1]))
    return [Place(_join(base, url), title, "", text[at:starts[n + 1][0] if n + 1 < len(starts) else len(text)])
            for n, (at, title, url) in enumerate(starts)]


_LISTED = re.compile(r"^[ \t]*[-*][ \t]+\[([^\]\n]+)\]\(<?([^\s)>]+)>?\)[ \t]*(?:[:–—-]\s*)?([^\n]*)", re.M)


def from_list(text: str, base: str) -> list[Place]:
    """llms.txt: a list of links with a word about each."""
    places = {}
    for title, url, about in _LISTED.findall(text):
        places.setdefault(_join(base, url), Place(_join(base, url), title, about))
    for url, words in markdown_links(text, base).items():
        places.setdefault(url, Place(url, words))
    return list(places.values())


async def _file(reader: Reader, url: str) -> str:
    """The text of a file the site keeps for programs, or ""."""
    if reader.settings.respect_robots and not await reader.allowed_by_robots(url):
        return ""
    await reader._wait_turn(url)
    try:
        r, body = await reader._download(url, 30, max_bytes=FILE_BYTES, retry=False)
    except Exception:
        return ""
    text = body.decode("utf-8", "replace")
    if r.status_code >= 400 or text.lstrip()[:200].lower().startswith(("<!doctype", "<html")):
        return ""
    return text


async def places_of(reader: Reader, first: Page, start: str) -> tuple[list[Place], list[Place]]:
    """What the site says about its pages, from the fullest place it says it, and further llms.txt files with more of them."""
    host, folder = scope_of(first.url)
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(first.url))
    found: list[Place] = []
    lists: list[Place] = []
    if first.search_file and urlsplit(first.search_file).netloc.lower() == host:
        text = await _file(reader, first.search_file)
        read = from_mkdocs if first.search_file.endswith(".json") else from_sphinx if "Search.setIndex(" in text[:200] else from_mdbook
        base = urljoin(first.search_file, ".." if read is from_mkdocs else ".")
        try:
            found = await asyncio.to_thread(read, text, base) if text else []
        except Exception:  # whatever the file holds, the site's other lists are left
            found = []
        if read is from_sphinx and first.url.endswith("/") and not any(u.endswith(".html") for u in first.links):
            for p in found:  # this site leaves .html out of its addresses
                p.url = re.sub(r"(?:(?<=/)index)?\.html$", lambda m: "" if m[0].startswith("index") else "/", p.url)
    if len(found) < 3:
        found = []
        top = "/".join(folder.split("/")[:2]) + "/"  # /docs/ of /docs/platform/start/
        bases = list(dict.fromkeys((origin + folder, origin + top if folder != "/" else origin + "/", origin + "/")))
        for base in bases:
            if text := await _file(reader, base + "llms.txt"):
                found = await asyncio.to_thread(from_list, text, base)
                break
        more = [p for p in found if urlsplit(p.url).path.endswith(("/llms.txt", "/llms-full.txt"))]
        found = [p for p in found if p not in more]
        lists = [p for p in more if p.url.endswith("/llms.txt") and p.url not in {b + "llms.txt" for b in bases}
                 and urlsplit(p.url).netloc.lower() == host and not _languages(p.url) - _languages(first.url)]
        for base in bases if found or more else ():
            whole = await _file(reader, base + "llms-full.txt")
            if len(texts := await asyncio.to_thread(from_whole_text, whole, base)) >= 3:
                found = texts + found
                break
        if not any(p.text for p in found):
            found += [Place(u) for u in await sitemap_urls(reader, first.url)]
    return found + [Place(u, w) for u, w in (first.link_words or {}).items()], lists


async def searched(reader: Reader, first: Page, question: str, words: tuple[str, ...] = ()) -> list[Place]:
    """What the site's own search finds, in its order: the links of the result page that the start page does not have."""
    from urllib.parse import quote_plus

    look = words[0].split() if words else [w for w in re.split(r"\s+", re.sub(r"[^\w\s'’.@/-]", " ", question)) if asked(w) and w.casefold().strip(".") not in _ASKING]
    page = await reader._whole(first.search_page + quote_plus(" ".join(look)[:200]), "http", Want(raw=True), 30)
    if not page.ok:
        return []
    menus = {_page_key(u) for u in first.link_words or ()} | {_page_key(first.url), _page_key(first.search_page)}
    fresh = [Place(u, w) for u, w in (page.link_words or {}).items() if _page_key(u) not in menus and not u.startswith(first.search_page.split("?")[0])]
    for n, p in enumerate(fresh[:20]):
        p.found = n + 1
    return fresh[:20]


def _here(places: list[Place], start: str) -> list[Place]:
    """Each page once, only those of this part of the site and in the language of the start page."""
    scope = scope_of(start)
    languages = _languages(start)
    once: dict[str, Place] = {}
    for p in places:
        p.url = p.url.split("#")[0]
        if not p.url:
            continue
        p.title = " ".join(strip_invisible(p.title)[0].split())[:200]
        if p.url.lower().endswith((".md", ".txt")) or not in_scope(p.url, (scope[0], "/")):
            if urlsplit(p.url).netloc.lower() != scope[0] or not p.url.lower().endswith((".md", ".txt")):
                continue
        if _languages(p.url) - languages:
            continue
        have = once.setdefault(_page_key(p.url), p)
        if have is not p:
            have.title, have.about, have.text = have.title or p.title, have.about or p.about, have.text or p.text
            have.found = have.found or p.found
    return list(once.values())


# ---- which of them fit ----


def by_text(places: list[Place], question: str, start: str = "", words: tuple[str, ...] = (), kept: dict | None = None) -> list[Place]:
    """The pages with the best passages, when the site gives the text of its pages in one file."""
    some = [p for p in likely(places, question, 80, start, words, kept) if p.text]
    ranked = rank_pages([p.text for p in some], question, [p.title for p in some], words=words)
    return list(dict.fromkeys(some[r.page] for r in ranked[:60]))


def likely(places: list[Place], question: str, most: int = TITLES, start: str = "", words: tuple[str, ...] = (), kept: dict | None = None) -> list[Place]:
    """The pages that fit the question, best first, by what the site says about them. Those in the
    folder of the start address go first when they fit as well. kept holds what the model gave before."""
    kept = {} if kept is None else kept

    def scores(asked: str, those: list[int]) -> list[float]:
        said = [(id(model), asked, _said(places[i], inside)) for i in those]
        if new := list(dict.fromkeys(k for k in said if k not in kept)):
            kept.update(zip(new, model.scores(asked, [k[2] for k in new])))
        return [kept[k] for k in said]

    wanted = list(dict.fromkeys(asked(question) + terms(" ".join(words))))
    if not places or not wanted:
        return places[:most]
    inside = [re.compile(r"(?<![^\W_])" + re.escape(w), re.I) for w in wanted]
    parts = [((3.0, p.title), (1.5, _from_address(p.url)), (1.0, p.about), (0.5 if p.title else 1.0, p.text)) for p in places]
    size = [sum(len(t) for _, t in those) + 1 for those in parts]
    average = sum(size) / len(size)
    often = [[sum(w * min(len(pattern.findall(t)), 8) for w, t in those if t) for pattern in inside] for those in parts]
    count = [sum(1 for row in often if row[k]) for k in range(len(wanted))]
    weight = [math.log(1 + (len(places) - n + 0.5) / (n + 0.5)) for n in count]
    score = [sum(weight[k] * 2.2 * n / (n + 1.2 * (0.6 + 0.4 * size[i] / average)) for k, n in enumerate(often[i]) if n) for i in range(len(places))]
    if start:
        scope = scope_of(start)
        score = [n if in_scope(re.sub(r"\.(?:md|txt)$", "", p.url), scope) else 0.6 * n for n, p in zip(score, places)]
    best = sorted((i for i in range(len(places)) if score[i] > 0), key=lambda i: (-score[i], len(places[i].url)))[:most]
    model = models(question, [" ".join(p.title for p in places[:200])])[1]
    if model:
        if len(best) < most:  # none or few have a word of the question: the model may see what they are about
            others = sorted((i for i in range(len(places)) if score[i] <= 0), key=lambda i: (len(urlsplit(places[i].url).path.split("/")), len(places[i].url)))
            best += others[:most - len(best)]
        said = scores(f"{question} {', '.join(words)}".strip(), best)
        by_model = [i for _, i in sorted(zip(said, best), key=lambda pair: -pair[0])]
        place = {i: n for n, i in enumerate(by_model)}
        fits = {i: 1 / (n + 5) + 1 / (place[i] + 5) for n, i in enumerate(best)}
    else:
        fits = {i: 2 / (n + 5) for n, i in enumerate(best)}
    for i, p in enumerate(places):
        if p.found:
            fits[i] = fits.get(i, 0) + 1.5 / (p.found + 4)
    best = sorted(fits, key=lambda i: -fits[i])[:most]
    if model and words:  # a title is as short as they are, and says little to a whole question
        said = scores(", ".join(words), best)
        place = {i: n for n, (_, i) in enumerate(sorted(zip(said, best), key=lambda pair: -pair[0]))}
        fits = {i: 1 / (n + 5) + 1 / (place[i] + 5) for n, i in enumerate(best)}
        best.sort(key=lambda i: -fits[i])
    return [places[i] for i in best]


def _said(p: Place, inside: list[re.Pattern]) -> str:
    """What the model sees of a page that was not read: its title and the words about it that fit best."""
    about = p.about.split(" · ") if " · " in p.about else [p.about]
    about = sorted(about, key=lambda t: -sum(bool(k.search(t)) for k in inside))[:4]
    return f"{p.title or _from_address(p.url)}: {' · '.join(about)}"[:600]


# ---- the answer ----


async def ask_site(reader: Reader, start: str, question: str, words: list[str] | tuple[str, ...] = (), *, max_pages: int = MOST, max_chars: int | None = None,
                   mode: str = "auto", timeout: int = 45) -> Answer:
    """Find the pages of a site that fit a question, read them and return the passages that answer it.

    words: other words a page with the answer may use, such as "refund" for "How do I get my money back?"."""
    words = _check_words(words)
    question = _check_question(question, None, False, 0) or ""
    if not question:
        raise ValueError("question must be text of at most 1,000 characters")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    max_pages = max(1, min(int(max_pages), 20))
    limit = max_chars or ENOUGH
    start = _normalise(start)
    answer, begun = Answer(question, start), time.monotonic()
    want = Want()
    first = await reader._whole(start, mode, want, timeout)
    if not first.ok:
        answer.error, answer.read = first.error, [first]
        return answer
    known = reader._places.get(_page_key(first.url))
    if known is None or time.monotonic() - known[0] > reader.settings.cache_seconds:
        found, lists = await places_of(reader, first, start)
        known = [time.monotonic(), _here(found, first.url), lists]
        reader._places[_page_key(first.url)] = known
        while len(reader._places) > 8:
            reader._places.pop(next(iter(reader._places)))
    if known[2]:  # those that fit the question
        lists = (await asyncio.to_thread(likely, known[2], question, words=words))[:LISTS]
        known[2] = [p for p in known[2] if p not in lists]
        texts = await asyncio.gather(*(_file(reader, p.url) for p in lists))
        known[1] = _here(known[1] + [q for p, text in zip(lists, texts) for q in from_list(text, p.url)], first.url)
    places = list(known[1])
    if first.search_page and not any(p.text for p in places):
        places = _here(await searched(reader, first, question, words) + places, first.url)
    whole_text = sum(bool(p.text and " " in p.text and "\n" in p.text) for p in places) > len(places) / 3
    seen, read, ranked, texts = {_page_key(first.url)}, [first], [], []
    failed, clear, order, kept = 0, False, [], {}
    while True:
        left = [p for p in places if _page_key(p.url) not in seen]
        room = min(PAGES, max_pages + 1 + failed - len(seen))
        group, named = [], {p.title for p in read if p.title}
        order = await asyncio.to_thread(by_text if whole_text else likely, left, question, start=first.url, words=words, kept=kept)
        for p in order if room > 0 and failed < 6 else ():
            if p.title and p.title in named and len(left) > 50:
                continue  # the same page for another version
            named.add(p.title)
            group.append(p)
            if len(group) >= room:
                break
        if not group and texts:
            break
        seen |= {_page_key(p.url) for p in group}
        fresh = [first] if not ranked and not texts else []
        for page in await asyncio.gather(*(reader._whole(p.url, mode, want, timeout) for p in group)):
            if not page.ok:
                failed += 1
            elif not any(_page_key(page.url) == _page_key(q.url) for q in read):
                read.append(page)
                fresh.append(page)
                have = {_page_key(p.url) for p in places}
                places += [p for p in _here([Place(u, w) for u, w in (page.link_words or {}).items()], first.url) if _page_key(p.url) not in have]
        new = [_without_copies(p)[0] if p.mode in PLAIN else await asyncio.to_thread(drop_link_targets, _without_copies(p)[0]) for p in fresh]
        found = await asyncio.to_thread(rank_pages, new, question, [p.title or "" for p in fresh], [not p.plain_text and p.mode not in PLAIN for p in fresh], words)
        for p in found:
            p.page += len(texts)
        texts += new
        ranked = sorted(ranked + found, key=lambda p: (-p.score, p.page, p.start))
        clear = bool(ranked) and ranked[0].fit >= CLEAR and models(question, texts)[1] is not None
        clear = clear and (len(read) > max_pages or bool(await asyncio.to_thread(sure, ranked, question, texts)))
        if not group or clear or whole_text or time.monotonic() - begun > LATE or any(p.text for p in group):
            break
    answer.clear = clear
    if not clear:
        answer.others = [p for p in order if _page_key(p.url) not in seen][:OTHERS]
    answer.read, answer.known = read, len({_page_key(p.url) for p in places} | seen)
    if not ranked:
        return answer
    answer.answered = await asyncio.to_thread(sure, ranked, question, texts)
    chosen = pick(ranked, limit, texts)
    best = {n: max(p.score for p in chosen if p.page == n) for n in {p.page for p in chosen}}
    for n in sorted(best, key=lambda n: -best[n]):
        answer.pages.append(_with_passages(read[n], texts[n], [p for p in chosen if p.page == n]))
    return answer


def _with_passages(page: Page, text: str, chosen: list[Piece]) -> Page:
    from dataclasses import replace

    shown = show(text, chosen, page.title or "")
    copies = _without_copies(page)[1]
    if copies:
        shown += "\n\n" + copies
    return replace(page, markdown=shown, chars=len(shown), total_chars=len(text),
                   passages=[{"heading": p.path, "start": p.start, "chars": p.end - p.start} for p in chosen])
