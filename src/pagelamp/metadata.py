"""Who wrote a page and when, from what the page states about itself.

trafilatura guesses when a page says nothing: the date of a code example, "last updated", or the
day a manual was built came out as the day of publication. A guess has to be backed by the page."""
from __future__ import annotations

import datetime
import json
import re
import unicodedata

_ARTICLE = re.compile(r"(?:Article|Posting|Report|WebPage|Recipe|Review|HowTo|Book|CreativeWork|VideoObject"
                      r"|QAPage|Question|Course|Product|SoftwareApplication|Event)$")
_PUBLISHED = re.compile(r"(?:publish|issued|pubdate|pub[-_.]date|date[-_.]?created|created[-_.]?date|sailthru\.date)"
                        r"|^(?:date|dc\.date|dcterms\.date|article:published)$", re.I)
_UPDATED = re.compile(r"updat|modifi|revis|edited|last[-_ ]?(?:change|build|generat|review)|cached|render|generated|"
                      r"aktualisiert|mis à jour|actualizad|更新|修改|수정|обновл", re.I)
_RELEASED = re.compile(r"publi(?:sh|cad|é|zier|cat)|veröffentlicht|posted|опублик|发布|發佈|公開", re.I)
_AUTHOR_METAS = ("author", "article:author", "dc.creator", "parsely-author")
_NOT_NAMES = re.compile(
    r"(?:the )?(?:author|name|editors?|guest|staff|unknown|anonymous|by|get|dealer|home|menu)s?|(?:sign|log)[- ]?(?:in|up|out)|"
    r"(?:view|read|see|all|more)(?: \w+)? (?:posts?|articles?|by)|(?:mon|tues?|wed|thu|thurs|fri|sat|sun)?(?:day)? ?"
    r"(?:jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec)|this page last|authorized dealer", re.I)
_BYLINE = re.compile(r"author|byline|by-?line|writer|posted-?by|contributor|creator", re.I)
_PLACE = re.compile(r"date|time|publish|posted|byline|meta|author|entry|info", re.I)
_OTHERS = re.compile(r"(?:^|[-_ ])(?:comments?|comment-?list|repl(?:y|ies)|related\w*|recent\w*|site-?footer|copyright)(?:$|[-_ ])", re.I)
_SIDE = re.compile(r"(?:^|[-_ ])(?:side-?bar|widgets?)(?:$|[-_ ])", re.I)
_NOT_HERE = ("pre", "code", "footer", "nav", "script", "style", "template", "noscript", "select", "textarea", "svg")
_YEAR = re.compile(r"(?:19|20)\d\d")
_WORDS_AFTER = re.compile(r"[\s,;|·•-]+(?:published|updated|posted|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
                          r"|january|february|march|april|june|july|august|september|october|november|december)\b.*$", re.I)
_MONTHS = {name: n for n, names in enumerate((
    "jan january januar janvier enero gennaio janeiro januari janv ene gen", "feb february februar fevrier febrero febbraio fevereiro februari fevr fev",
    "mar march marz mars marzo marco maart mrz", "apr april avril abril aprile avr abr", "may mai mayo maggio maio mei mag",
    "jun june juni juin junio giugno junho giu", "jul july juli juillet julio luglio julho juil lug", "aug august aout agosto augustus ago",
    "sep sept september septembre septiembre settembre setembro set", "oct october oktober octobre octubre ottobre outubro okt ott out",
    "nov november novembre noviembre novembro", "dec december dezember decembre diciembre dicembre dezembro dez dic"), 1) for name in names.split()}
_DATES = (  # the order of the groups: year, month, day; day, month, year; month, day, year
    ("ymd", re.compile(r"(?<!\d)((?:19|20)\d\d)([-/.])(\d{1,2})\2(\d{1,2})(?!\d)")),
    ("ymd", re.compile(r"(?<!\d)((?:19|20)\d\d) ?([年년.]) ?(\d{1,2}) ?[月월.] ?(\d{1,2})(?: ?[日일.]|(?!\d))")),
    ("dmy", re.compile(r"(?<!\d)(\d{1,2})(st|nd|rd|th|er|\.|º)?[ -](?:de |of )?([a-z]{3,10})\.?,?[ -](?:de |del )?((?:19|20)\d\d)(?!\d)")),
    ("mdy", re.compile(r"(?<![a-z])([a-z]{3,10})(\.)? (\d{1,2})(?:st|nd|rd|th)?,? ((?:19|20)\d\d)(?!\d)")),
    ("num", re.compile(r"(?<!\d)(\d{1,2})([-./])(\d{1,2})\2((?:19|20)\d\d)(?!\d)")),
)


def _from_byline(doc, guess: str) -> str:
    """The guessed names, when the page has them beside "by" or in a place for the author, and when
    it does not name several authors, as the front page of a blog does."""
    names = [n for n in map(_name, guess.split(";")) if n]
    if not names:
        return ""
    places = [el for el in doc.iter("a", "span", "p", "div", "address", "cite", "strong", "li", "small", "b", "h4", "h5", "h6")
              if _BYLINE.search(f"{el.get('class') or ''} {el.get('rel') or ''} {el.get('itemprop') or ''} {el.get('id') or ''}")
              and 2 < len(el.text_content().strip()) < 200 and not any(
                  up.tag in ("footer", "nav") or _OTHERS.search(up.get("class") or "") for up in el.iterancestors())]
    links = {" ".join(el.text_content().split()).lower() for el in places if el.get("rel") == "author" or el.tag == "a"}
    article = any("article" in (m.get("content") or "").lower() for m in doc.iter("meta") if m.get("property") == "og:type")
    if not article and len({n for n in links if _name(n)}) > 2 + len(names):
        return ""
    near = " | ".join(" ".join(el.text_content().split()) for el in places).lower()
    if any(names[0].lower() in " ".join(el.text_content().split()).lower() for el in doc.iter("footer")) and names[0].lower() not in near:
        return ""
    return "; ".join(names)


def _dates(text: str) -> list[tuple[int, int, set[str]]]:
    """Every date written in a text: start, end and the days it can mean (3/4/2024 can mean two)."""
    plain = "".join(c if unicodedata.category(c) != "Mn" else "" for c in unicodedata.normalize("NFD", text.lower())) \
        if not text.isascii() else text.lower()
    plain = unicodedata.normalize("NFC", plain)
    out = []
    for order, pattern in _DATES:
        for m in pattern.finditer(plain):
            a, b, c = m[1], m[3], m[4]
            if order == "ymd":
                found = [(a, b, c)]
            elif order == "num":
                found = [(c, b, a)] if m[2] == "." else [(c, a, b), (c, b, a)]
            else:
                word, day = (b, a) if order == "dmy" else (a, b)
                if word not in _MONTHS:
                    continue
                found = [(c, _MONTHS[word], day)]
            days = set(filter(None, (_calendar(*map(int, f)) for f in found)))
            if days and not any(s < m.end() and m.start() < e for s, e, _ in out):
                out.append((m.start(), m.end(), days))
    return sorted(out, key=lambda d: d[0])


def _calendar(year: int, month: int, day: int) -> str:
    try:
        date = datetime.date(year, month, day)
    except ValueError:
        return ""
    return date.isoformat() if 1980 < year and date <= datetime.date.today() + datetime.timedelta(days=2) else ""


def _day(value) -> str:
    """The calendar day in a stated date, as it is written there; "" for anything else."""
    text = str(value or "")[:200]
    m = re.match(r"\s*(\d{4})-?(\d{2})-?(\d{2})(?!\d)", text)
    if m:
        return _calendar(*map(int, m.groups()))
    days = [d for _, _, d in _dates(text)]
    return min(days[0]) if days and len(days[0]) == 1 else ""


def _seen(value, shown: set[str]) -> str:
    """The day of a stated moment as readers of the page see it: sites state it in UTC, where it
    can be tomorrow already."""
    day = _day(value)
    m = re.match(r"\s*\d{4}-?\d\d-?\d\d[T ](\d\d):?\d\d.*?(?:Z|[+-]\d\d:?\d\d)\s*$", str(value or ""))
    if day and m and day not in shown:
        before, after = ((datetime.date.fromisoformat(day) + datetime.timedelta(days=n)).isoformat() for n in (-1, 1))
        if int(m[1]) < 13 and before in shown:
            return before
        if int(m[1]) > 9 and after in shown:
            return after
    return day


def _json_ld(doc) -> list[dict]:
    """The objects of the page's JSON-LD, graphs taken apart, at most 200."""
    out: list[dict] = []
    for script in doc.xpath("//script[@type='application/ld+json']")[:20]:
        try:
            todo = [json.loads(script.text or "", strict=False)]
        except ValueError:
            continue
        while todo and len(out) < 200:
            item = todo.pop(0)
            if isinstance(item, list):
                todo = item + todo
            elif isinstance(item, dict):
                out.append(item)
                todo += [item[k] for k in ("@graph", "mainEntity", "mainEntityOfPage") if isinstance(item.get(k), (list, dict))]
    return out


def _kinds(item: dict) -> list[str]:
    kind = item.get("@type") or ""
    return [str(k) for k in kind] if isinstance(kind, list) else [str(kind)]


def _name(value) -> str:
    """A name as it stands, or "" when it is an address, an id or a login."""
    name = re.sub(r"\s+", " ", str(value or "")).strip(" ,;|")
    name = re.sub(r"^(?:(?:analysis |opinion |story |words )?by|von|par|por|text|текст)[:\s]+(?=\S)", "", name, flags=re.I)
    name = _WORDS_AFTER.sub("", " " + name).strip(" ,;|")
    if not 1 < len(name) <= 120 or name.startswith(("-", "@", "#")) or "://" in name or "/" in name \
            or not re.search(r"[^\W\d_]", name) or name.lower() in ("admin", "administrator", "root", "user", "author", "none", "null") \
            or re.fullmatch(r"[\w-]*\d{3,}[\w-]*", name) or _NOT_NAMES.fullmatch(name) or re.search(r"[@§{}<>©]|\w\.\w+\.\w", name):
        return ""
    return name


def _authors(items: list[dict]) -> str:
    if any("Product" in _kinds(i) for i in items):
        items = [i for i in items if "Review" not in _kinds(i)]
    by_id = {i["@id"]: i for i in items if isinstance(i.get("@id"), str) and i.get("name")}
    for item in items:
        if not item.get("author") or not any(_ARTICLE.search(k) for k in _kinds(item)):
            continue
        people = item["author"] if isinstance(item["author"], list) else [item["author"]]
        names = []
        for person in people[:10]:
            if isinstance(person, dict):
                person = person if person.get("name") else by_id.get(person.get("@id"), {})
                if "Organization" in _kinds(person):
                    continue  # the site itself; it is in site_name
                person = person.get("name")
            for name in person if isinstance(person, list) else [person]:
                if isinstance(name, str) and (name := _name(name)) and name not in names:
                    names.append(name)
        if names:
            return "; ".join(names)
    return ""


def _shown(doc) -> list[tuple[set[str], str, int]]:
    """The dates that the page shows as its own, in order: the days, "published", "updated",
    "shown" or "" (in running text), and the letters between the date and the main heading."""
    heading, size = next(doc.iter("h1"), None), len(doc.text_content())
    out: list[tuple[set[str], str, int]] = []
    before, count, title_at = "", 0, 0
    skip = None
    for event, el in _walk(doc):
        if skip is not None:
            if event == "end" and el is skip:
                skip = None
            else:
                continue
        if event == "start":
            names = f"{el.get('class') or ''} {el.get('id') or ''}"
            if el.tag in _NOT_HERE or el.tag not in ("html", "body", "main", "article") and _OTHERS.search(names) \
                    or el.tag == "table" and el.find(".//h1") is None \
                    or (el.tag == "aside" or _SIDE.search(names)) and 400 < len(el.text_content()) < size / 3 and el.find(".//h1") is None:
                skip = el
                continue
            piece, holder = el.text or "", el
            if el.tag in ("time", "relative-time") and not _dates(piece):
                stamp = _day(el.get("datetime"))
                if stamp and len(el.text_content()) < 60:
                    piece = f"{piece} {stamp}"
        else:
            piece, holder = el.tail or "", el.getparent()
            if el is heading:
                title_at = count
        if not piece.strip():
            continue
        text, rest = before + " " + piece, 0
        if _YEAR.search(piece):
            for start, end, days in _dates(text):
                if end <= len(before):
                    continue
                words = text[max(rest, start - 40):start]
                out.append((days, _kind(holder, words, text[end:end + 25], len(piece)), count - title_at + 1 if title_at else 0))
                rest = end
        count += len(piece)
        before = text[max(rest, len(text) - 40):] if len(text) < 5000 else ""
        if len(out) > 60:
            break
    return out


def _walk(doc):
    import lxml.etree

    body = doc.find(".//body")
    return lxml.etree.iterwalk(body if body is not None else doc, events=("start", "end"), tag=lxml.etree.Element)


def _kind(el, words: str, after: str, length: int) -> str:
    """What a date is, from the words before it, then from the names around it."""
    said = [(m.start(), kind) for kind, pattern in (("updated", _UPDATED), ("published", _RELEASED)) for m in pattern.finditer(words)]
    if said:
        return max(said)[1]
    own = f"{el.get('class') or ''} {el.get('itemprop') or ''}"
    above = [a for a, _ in zip(el.iterancestors(), range(3))]
    around = " ".join(f"{a.get('class') or ''} {a.get('id') or ''}" for a in above if a.tag not in ("html", "body", "article", "main"))
    for names in (own, around):
        if re.search(r"publi|posted|pubdate|(?:^|[-_ ])created", names, re.I):
            return "published"
        if _UPDATED.search(names):
            return "updated"
    if el.tag in ("time", "relative-time") or length < 120 and _PLACE.search(f"{own} {around}"):
        return "shown"
    return ""


def stated(html: str, url: str | None, author: str, published: str) -> dict:
    """Author, day of publication and day of the last change; author and published are the guesses."""
    import lxml.html

    doc = lxml.html.fromstring(html)
    items = _json_ld(doc)
    metas = [((m.get("property") or m.get("name") or m.get("itemprop") or "").strip(), m.get("content") or "")
             for m in doc.iter("meta")]
    out = {"author": _authors(items), "published": "", "updated": ""}
    if not out["author"]:
        named = [_name(m.get("content")) for m in doc.iter("meta")
                 if (m.get("property") or m.get("name") or "").strip().lower() in _AUTHOR_METAS]
        out["author"] = next(filter(None, named), "") or _from_byline(doc, author)
    dates = _shown(doc)
    shown = set().union(*[days for days, kind, _ in dates if kind][:3])
    main = [i for i in items if any(_ARTICLE.search(k) for k in _kinds(i))]
    days = [_seen(i.get("datePublished") or i.get("dateCreated"), shown) for i in main] \
        + [_seen(v, shown) for n, v in metas if _PUBLISHED.search(n) and not _UPDATED.search(n)] \
        + [_seen(t.get("datetime") or t.get("content"), shown) for t in doc.xpath("//*[@itemprop='datePublished' or @itemprop='dateCreated'][1] | //time[@pubdate]")] \
        + [_day(i.get("value")) for i in doc.xpath("//input[@type='hidden']")
           if _PUBLISHED.search(f"{i.get('class') or ''} {i.get('name') or ''}")]
    in_url = re.search(r"/((?:19|20)\d\d)[/-](\d\d)[/-](\d\d)(?=[/-]|$)", url or "")
    days.append(_day("-".join(in_url.groups())) if in_url else "")
    changed = [_seen(i.get("dateModified"), shown) for i in main] \
        + [_seen(v, shown) for n, v in metas if re.search(r"modified|updated|last-update", n, re.I)] \
        + [_seen(t.get("datetime") or t.get("content"), shown) for t in doc.xpath("//*[@itemprop='dateModified']")]
    out["published"], out["updated"] = next(filter(None, days), ""), next(filter(None, changed), "")
    own = [(day, kind, far) for day, kind, far in dates if kind]
    if not out["published"]:
        out["published"] = _from_text(own, published, out["updated"])
    if not out["updated"]:
        out["updated"] = next((min(day) for day, kind, _ in own if kind == "updated" and len(day) == 1), "")
    return out


def _from_text(own: list, guess: str, updated: str) -> str:
    """The day of publication from the dates that the page shows, not from a list of other pages."""
    said = [day for day, kind, _ in own if kind == "published"]
    if len({min(d) for d in said}) == 1 or said and guess in said[0]:
        return guess if guess in said[0] else min(said[0]) if len(said[0]) == 1 else ""
    seen = [(day, far) for day, kind, far in own if kind != "updated"]
    if guess and guess != updated and any(guess in day for day, _ in seen):
        return guess
    if seen and len({min(d) for d, _ in seen}) < 3 and 0 < abs(seen[0][1]) < 400 and len(seen[0][0]) == 1:
        return min(seen[0][0])
    return ""
