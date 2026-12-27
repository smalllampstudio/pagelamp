"""Who wrote a page and when, from what the page states about itself.

trafilatura guesses when a page says nothing: the date of a code example, "last updated", or the
day a manual was built came out as the day of publication. A guess has to be backed by the page."""
from __future__ import annotations

import datetime
import json
import re

_ARTICLE = re.compile(r"(?:Article|Posting|Report|WebPage|Recipe|Review|HowTo|Book|CreativeWork|VideoObject"
                      r"|QAPage|Course|Product|SoftwareApplication|Event)$")
_PUBLISHED = re.compile(r"(?:publish|issued|pubdate|pub[-_.]date|date[-_.]?created|created[-_.]?date|sailthru\.date)"
                        r"|^(?:date|dc\.date|dcterms\.date|article:published)$", re.I)
_UPDATED = re.compile(r"updat|modifi|revis|edited|last[-_ ]?(?:change|build|generat|review)|cached|render|generated|"
                      r"aktualisiert|mis à jour|actualizad|更新|修改|수정|обновл", re.I)
_RELEASED = re.compile(r"publi(?:sh|cad|é|zier|cat)|veröffentlicht|posted|опублик|发布|發佈|公開", re.I)
_AUTHOR_METAS = ("author", "article:author", "dc.creator", "parsely-author")
_PLACE = re.compile(r"date|time|publish|posted|byline|meta|author|entry|info", re.I)
_WORDS_AFTER = re.compile(r"[\s,;|·•-]+(?:published|updated|posted|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
                          r"|january|february|march|april|june|july|august|september|october|november|december)\b.*$", re.I)
_WRITTEN_DAY = re.compile(r"\b([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})\b"  # May 6, 2024 or 6 May 2024
                          r"|\b(\d{1,2}) ([A-Za-z]{3})[a-z]*\.? (\d{4})\b")
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def _day(value) -> str:
    """The calendar day in a stated date, as the page writes it (no time zone shift); "" for anything else."""
    m = re.match(r"\s*(\d{4})-?(\d{2})-?(\d{2})(?!\d)", str(value or ""))
    if m:
        year, month, day = map(int, m.groups())
    else:
        m = _WRITTEN_DAY.search(str(value or ""))
        name = (m[1] or m[5]).lower() if m else ""
        if name not in _MONTHS:
            return ""
        year, month, day = int(m[3] or m[6]), _MONTHS.index(name) + 1, int(m[2] or m[4])
    try:
        date = datetime.date(year, month, day)
    except ValueError:
        return ""
    return date.isoformat() if 1980 < year and date <= datetime.date.today() + datetime.timedelta(days=2) else ""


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
            or re.fullmatch(r"[\w-]*\d{3,}[\w-]*", name):
        return ""
    return name


def _authors(items: list[dict]) -> str:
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


def _backed(doc, guess: str) -> tuple[bool, bool]:
    """Whether the page shows this day as its date, and whether it calls it an update."""
    date = datetime.date.fromisoformat(guess)
    forms = {guess, guess.replace("-", "/"), f"{date:%B} {date.day}, {date.year}", f"{date:%b} {date.day}, {date.year}",
             f"{date:%b}. {date.day}, {date.year}", f"{date.day} {date:%B} {date.year}", f"{date.day} {date:%b} {date.year}",
             f"{date:%d.%m.%Y}", f"{date:%d/%m/%Y}", f"{date:%m/%d/%Y}", f"{date.month}/{date.day}/{date.year}",
             f"{date.year}年{date.month}月{date.day}日"}
    shown = updated = False
    for el in doc.iter():
        if not isinstance(el.tag, str) or el.tag in ("script", "style", "pre", "code", "html", "head", "body"):
            continue
        own = " ".join(filter(None, [el.text, el.get("datetime"), *(c.tail for c in el)]))
        if len(own) > 2000 or not any(form in own for form in forms):
            continue
        above = [el, *list(el.iterancestors())[:3]]
        if any(a.tag in ("pre", "code", "footer") or a.tag == "table" and a.find(".//h1") is None for a in el.iterancestors()):
            continue
        names = " ".join(f"{a.get('class') or ''} {a.get('id') or ''} {a.get('itemprop') or ''}" for a in above)
        near = " ".join(" ".join(a.itertext())[:300] for a in above[:3] if len(a.text_content()) < 300)
        if _UPDATED.search(names) or _UPDATED.search(near):
            updated = True
        elif el.tag == "time" or _PLACE.search(names) or _RELEASED.search(near):
            shown = True
    return shown, updated and not shown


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
        out["author"] = next(filter(None, named), "") or "; ".join(filter(None, map(_name, author.split(";"))))
    main = [i for i in items if any(_ARTICLE.search(k) for k in _kinds(i))]
    days = [_day(i.get("datePublished")) for i in main] \
        + [_day(v) for n, v in metas if _PUBLISHED.search(n) and not _UPDATED.search(n)] \
        + [_day(t.get("datetime") or t.get("content")) for t in doc.xpath("//*[@itemprop='datePublished'] | //time[@pubdate]")] \
        + [_day(i.get("value")) for i in doc.xpath("//input[@type='hidden']")
           if _PUBLISHED.search(f"{i.get('class') or ''} {i.get('name') or ''}")]
    in_url = re.search(r"/((?:19|20)\d\d)[/-](\d\d)[/-](\d\d)(?=[/-]|$)", url or "")
    days.append(_day("-".join(in_url.groups())) if in_url else "")
    changed = [_day(i.get("dateModified")) for i in main] \
        + [_day(v) for n, v in metas if re.search(r"modified|updated|last-update", n, re.I)] \
        + [_day(t.get("datetime") or t.get("content")) for t in doc.xpath("//*[@itemprop='dateModified']")]
    out["published"], out["updated"] = next(filter(None, days), ""), next(filter(None, changed), "")
    if not out["published"] and published:
        shown, updated = _backed(doc, published)
        if shown and published != out["updated"]:
            out["published"] = published
        elif updated and not out["updated"]:
            out["updated"] = published
    return out
