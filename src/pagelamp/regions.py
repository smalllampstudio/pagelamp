"""Decide which parts of a web page are its content.

The page is taken as a tree and whole parts are left out: menus, footers, pop-ups, "you may also
like". Every part left out is recorded with the reason, see Reading.dropped. A part is never left
out when it holds the main heading or a large share of the text, and when little is left at the
end, the whole page is given instead. writer.py turns what is left into Markdown.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

from .tables import square_tables
from .writer import HEADINGS, NEVER, SELF_LINKS, Writer, _MONEY, _READER_ONLY, _classes

LARGE = 0.45  # a part with this share of the text is content, whatever its name
REGION = .35  # share of the text a <main> or <article> must hold to stand for the page
CONSENT = "cookie notice"
LEAST = 250  # characters; with less than this the page is read whole

_WORD = r"(?:^|[-_\s])(?:%s)(?:$|[-_\s])"
# Names that sites give to parts beside the content.
_BESIDE = re.compile(_WORD % (
    r"related(?:[-_]\w+)?|related(?:products|posts|articles|items|content|topics)|recommend(?:ed|ations?|er)?|"
    r"also-?(?:like|bought|viewed)\w*|up-?sells?|cross-?sells?|similar(?:[-_]\w+)?|recently-?viewed|"
    r"cookies?(?:[-_]\w+)?|modals?|pop-?ups?|lightbox|drawer|off-?canvas|toasts?|snackbar|newsletters?|subscri(?:be|ption-?form)|"
    r"share|sharing|share[-_](?:\w+)|social|social-?(?:\w+)|sharedaddy|breadcrumbs?|mega-?menu|nav-?bar|site-?(?:header|footer|nav)|"
    r"widget-?area|mini-?cart|cart-?drawer|skip-?links?|login|sign-?in|sign-?up|announcement\w*|top-?bar|promo-?bar|"
    r"back-?to-?top|advert(?:s|ising|isements?)?|ad-?(?:slot|unit|container|wrapper)|sponsored|outbrain|taboola|"
    r"pagination|pager|prev-?next|post-?navigation|feedback|edit-?this-?page|page-?edit|author-?(?:box|bio)")
    + r"|(?:^|\s)(?:ads?|(?:site|page|main|global|app|wrapper)?[-_]?footer(?:[-_]\w+)*)(?:\s|$)", re.I)
# Names that also stand for content, such as a restaurant's menu: only with little besides links.
_MENU = re.compile(_WORD % r"(?:side|main|top|sub|mega|mobile|local|global|root|page|doc|docs|left|right|sec|footer|header)?-?"
                           r"(?:menu|nav|navigation|bar|toolbar|toc|dropdown(?:-?(?:panel|content|list))?|tagcloud|links|categories|filters?|facets?|rail)", re.I)
_CONSENT = re.compile(r"(?:^|[\s_-])(?:cookies?|consent|gdpr)[\s_-]?(?:banner|notice|bar|pop-?up|dialog|modal|overlay|wall|message|prompt|sdk|"
                      r"container|law|settings|preferences)(?:$|[\s_-])|onetrust|cookiebot|cc-window|cookieconsent|(?:^|\s)ot-sdk-", re.I)
_OVERLAY = re.compile(r"(?=.*(?:^|\s)(?:p-)?fixed(?:\s|$)).*(?:^|\s)inset-0(?:\s|$)", re.S)
_POPUP = re.compile(r"modal|pop|drawer|canvas|lightbox", re.I)
_OPENED = re.compile(r"detail|descri|spec|measure|dimension|ingredient|material|faq", re.I)
# What forum software puts beside every post.
_POSTER = re.compile(r"(?:^|\s)(?:signature|message-signature|sig|-flair|postprofile|message-userExtras|message-userTitle|"
                     r"message-avatar|userBanner|cAuthorPane_info|ipsComment_badges|user-?(?:stats|extras|badges?)|author-?stats|"
                     r"poster_info|postbit_?(?:userinfo|postcount|stats)?|user-gravatar\d+|gravatar-wrapper-\d+|post-menu)(?:\s|$)", re.I)
# What a reader presses. A part that says only this is not content.
_CONTROL = re.compile(
    r"\W*(?:share|share (?:this|on|via|to|on other sites|this (?:post|answer|question|page)|link)|link to (?:post|comment)|copy(?: link| code| page)?|"
    r"copied!?|reply(?: with quote)?|quote|report(?: (?:post|this|abuse))?|like|follow|following|save|print|edit|flag|top|back to top|"
    r"go to top|add a comment|improve this (?:answer|question)|cite|permalink|parent|skip to (?:main )?content|skip to (?:footer|navigation)|"
    r"add to (?:cart|bag|basket|wish ?list|favou?rites|compare|list)|quick (?:view|look|shop|add)|compare|buy now|notify me|"
    r"show (?:more|less)|view (?:more|less)|see (?:more|less)|read less|load more|expand|collapse|close|open|menu|search|login|log in|sign in|"
    r"sign up|register|previous|prev|next|loading|submit|cancel|apply|clear(?: all)?|reset|filter|sort(?: by)?|advertisement|"
    r"in den warenkorb|merken|teilen|drucken|antworten|zitieren|ajouter au panier|partager|imprimer|répondre|añadir al carrito|"
    r"compartir|responder|aggiungi al carrello|condividi|adicionar ao carrinho|compartilhar)\W*", re.I)
_BACK = r"(?:prev(?:ious)?|older|newer|zurück|vorherige[rs]?|précédent|anterior)"
_ON = r"(?:next|weiter|nächste[rs]?|suivant|siguiente|próximo|seguinte)"
# "Previous: Pods Next: Ingress", "Next page", "← Pods"; not "Next steps", a link of the text
_TURN = re.compile(rf"\s*(?:[«‹←]\s*\w|{_BACK}\b.*\b{_ON}\b|(?:{_BACK}|{_ON})\s*(?:[:→»›]|(?:page|post|article|chapter|topic)\b))", re.I | re.S)
_TITLE_TOO = ("form", "a control", "named 'feedback'")
MENU_WORDS = 25  # letters per link; the links of a menu are shorter than titles
_NOTE = re.compile(r"note|tip|callout|admonition|warning|caution|danger|important|hint|info|aside", re.I)
_ROLES = {"navigation": "menu", "dialog": "pop-up", "alertdialog": "pop-up", "banner": "page header",
          "contentinfo": "footer", "search": "search", "complementary": "beside the content", "menu": "menu",
          "menubar": "menu", "toolbar": "menu"}
_MORE = re.compile(
    r"\W*(?:related|you (?:may|might)|(?:discover |read |see |view |explore |shop )?more (?:from|in|on|like|posts|articles|products|stories|to )|"
    r"read (?:more|next)|also in\b|also from|popular|most (?:popular|read|viewed)|trending|recommended|recommendations|customers (?:also|who)|"
    r"similar|people also|recently viewed|frequently bought|latest (?:news|posts|articles|stories)|recent posts|about the author|leave a |"
    r"share (?:this|on|via)|sign up|subscribe|newsletter|join (?:our|the)|follow us|stay (?:in touch|connected|up)|need help|"
    r"was this (?:page|article|helpful)|table of contents|on this page|in this article|quick links|"
    r"ähnliche|das könnte|weitere (?:artikel|produkte|beiträge)|kunden (?:kauften|die)|zuletzt angesehen|auf dieser seite|"
    r"articles? (?:similaires|liés|connexes)|vous aimerez|à lire aussi|dans la même|produits (?:similaires|associés)|"
    r"artículos relacionados|productos relacionados|también te puede|te puede interesar|"
    r"articoli correlati|potrebbe(?:ro)? interessarti|prodotti correlati|artigos relacionados|você também|produtos relacionados|"
    r"gerelateerd|anderen bekeken|relaterade|関連|おすすめ|こちらもおすすめ|相关|相關|推荐|推薦|관련|похожие|читайте также|с этим товаром)", re.I)
_PANEL = re.compile(r"tab|panel|accordion|collaps|expand|toggle|details|answer|faq|content|spec|description", re.I)
_CSS_HIDDEN = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_UNSEEN_WORDS = ".//*[contains(@class,'only') or contains(@class,'hidden') or contains(@class,'Hidden') or contains(@class,'reader')]"
_TICK = re.compile(r"(?:^|[-_/#\s])(?:check(?:ed|mark)?|tick|yes|included|available)(?:$|[-_.\s])", re.I)
_CROSS = re.compile(r"(?:^|[-_/#\s])(?:x-?mark|cross|times|close|no|not-?(?:included|available)|unavailable|minus|dash)(?:$|[-_.\s])", re.I)
_FIELDS = {"text", "email", "tel", "password", "search", "url", "date", "number"}


@dataclass
class Dropped:
    reason: str
    where: str  # <nav class="main-menu">
    chars: int
    text: str  # how it starts

    def __str__(self) -> str:
        return f"{self.reason}: {self.where} ({self.chars} characters) {self.text}"


@dataclass
class Reading:
    markdown: str = ""
    dropped: list[Dropped] = field(default_factory=list)
    manual: bool = False  # its titles link to themselves, as in the manual of a program
    listing: bool = False  # most titles lead to other pages: a blog's front page, a shop's category
    marked: bool = False  # the page says which part is its content
    kept: int = 0  # parts that are only here because the caller asked for them


class _Page:
    """The body of a page with the size of every part."""

    def __init__(self, doc, url: str = "", keep: tuple[str, ...] = ()):
        self.url = url.split("#")[0].rstrip("/")
        body = doc.find(".//body")
        self.body = body if body is not None else doc
        self.title = _plain((doc.findtext(".//title") or ""))
        self.dropped: list[Dropped] = []
        self.keep = [word.lower() for word in keep]
        self.kept: set = set()  # parts that the caller asked for by name, and all in them
        self.kept_parts: list = []
        self._free_what_a_drawing_swallowed()
        self._name_the_marks_in_tables()
        self._put_streamed_parts_in_place()
        self._texts_from_noscript()
        self.panels: set = set()  # what a tab shows
        self._name_the_panels()
        self._texts_of_drawings()
        for box in self.body.xpath(".//div[contains(@class, 'language-')][pre or div/pre]"):  # "sh" above the code
            for el in list(box):
                if el.tag in ("span", "div") and len(el) == 0 and f"language-{(el.text or '').strip().lower()}" in _classes(box):
                    _remove(el)
        for el in list(self.body.iter()):
            if el is not self.body and (not isinstance(el.tag, str) or el.tag in NEVER and el.tag not in ("select", "textarea")):
                _remove(el)
        self._measure()
        self.heading = self._main_heading()
        self.before = set()  # what stands before the title
        self.manual = 1 < sum(1 for h in self.body.iter(*HEADINGS) for a in h.iter("a") if _classes(a) & SELF_LINKS)
        self.opened = self._opened() | self.panels
        self.above = set(self.heading.iterancestors()) | {self.heading} if self.heading is not None else set()
        if self.heading is not None:
            for el in self.order:
                if el is self.heading:
                    break
                if el not in self.above:
                    self.before.add(el)

    def _opened(self) -> set:
        """Parts that a button or a tab on the page opens, except pop-ups and menus."""
        names = set()
        for el in self.body.iter("a", "button", "summary", "div", "h2", "h3", "h4", "li", "span"):
            for key in ("aria-controls", "data-target", "data-bs-target"):
                names.update((el.get(key) or "").replace("#", " ").split())
            if el.get("role") == "tab" and (el.get("href") or "").startswith("#"):
                names.add(el.get("href")[1:])
        return {el for el in self.body.xpath(".//*[@id]") if el.get("id") in names and el.get("role") not in _ROLES
                and el.tag not in ("nav", "dialog", "aside", "ul") and not _BESIDE.search(_names(el)) and not _MENU.search(_names(el))}

    def _free_what_a_drawing_swallowed(self) -> None:
        """A browser ends an <svg> that was not closed at the next <div>; this parser does not."""
        for svg in list(self.body.iter("svg", "select", "button", "iframe")):
            for at, child in enumerate(svg):
                if child.tag in ("div", "p", "section", "main", "article", "ul", "table", *HEADINGS):
                    if svg.tag == "button" and len(svg.text_content()) < 1000 or svg.getparent() is None:
                        break
                    moved = list(svg)[at:]
                    after = svg
                    for part in moved:
                        after.addnext(part)
                        after = part
                    break

    def _texts_of_drawings(self) -> None:
        """The sentences in a chart. Its numbers and the labels of its axes say nothing without the drawing."""
        for svg in list(self.body.iter("svg")):
            texts = [" ".join(t.text_content().split()) for t in svg.iter("text")]
            texts = [t for t in dict.fromkeys(texts) if len(re.findall(r"[^\W\d_]{2,}", t)) > 2]
            if texts and svg.getparent() is not None and svg.getparent().tag not in ("a", "button"):
                for t in reversed(texts):
                    p = svg.makeelement("p")
                    p.text = t
                    svg.addnext(p)

    def _name_the_panels(self) -> None:
        """Put the label of a tab above the text it opens, in place of a row of labels above all of them."""
        pairs = []
        tabs = self.body.xpath(".//*[@role='tab']")
        if tabs:
            by_id = {el.get("id"): el for el in self.body.xpath(".//*[@id]")}
            labelled = {el.get("aria-labelledby"): el for el in self.body.xpath(".//*[@role='tabpanel'][@aria-labelledby]")}
            for tab in tabs:
                href = tab.get("href") or ""
                panel = by_id.get(tab.get("aria-controls")) if tab.get("aria-controls") else None
                if panel is None and href.startswith("#") and len(href) > 1:
                    panel = by_id.get(href[1:])
                if panel is None and tab.get("id"):
                    panel = labelled.get(tab.get("id"))
                pairs.append((tab, panel))
            if all(panel is None for _, panel in pairs):
                pairs = []
                for row in self.body.xpath(".//*[@role='tablist']")[:200]:
                    own = row.xpath(".//*[@role='tab']")
                    if row.getparent() is not None:
                        panels = row.getparent().xpath(".//*[@role='tabpanel']")
                        if len(panels) == len(own):
                            pairs.extend(zip(own, panels))
        for row in {label.getparent() for label in self.body.iter("label")}:
            labels = [el for el in row if el.tag != "input"]
            blocks = row.getnext()
            if len(labels) > 1 and all(el.tag == "label" for el in labels) and blocks is not None and len(blocks) == len(labels):
                pairs.extend(zip(labels, blocks))
        for tab, panel in pairs:
            label = " ".join(" ".join(tab.itertext("*")).split())
            if panel is None or not label or len(label) > 80 or not isinstance(panel.tag, str) or panel.tag not in _PARTS \
                    or not _letters(panel.text_content()) or any(up is panel for up in tab.iterancestors()):
                continue
            first = next((el for el in panel.iter() if isinstance(el.tag, str) and (el.text or "").strip()), panel)
            coded = any(up.tag in ("pre", "code") for up in [first, *first.iterancestors()])
            if coded or " ".join(first.text_content().split()).lower() != label.lower():
                name = panel.makeelement("p")
                strong = name.makeelement("strong")
                strong.text = label
                name.append(strong)
                name.tail, panel.text = panel.text, None
                panel.insert(0, name)
            self.panels.add(panel)
            _remove(tab)

    def _name_the_marks_in_tables(self) -> None:
        """A cell with only a picture of a tick says whether a plan has a feature; give it words."""
        for cell in self.body.iter("td"):
            if len(cell) == 0 or len(cell.text_content()) > 200:
                continue
            seen = "".join(cell.xpath(".//text()[not(ancestor::svg)]"))
            told = [t for e in cell.xpath(_UNSEEN_WORDS) for t in [e.text_content()] if _READER_ONLY.search(e.get("class") or "")]
            if len(seen.strip()) > sum(len(t.strip()) for t in told):
                continue
            words = " ".join(" ".join(told).split())
            for el in cell.iter("svg", "img", "i", "span", "input", "div") if not words else ():
                title = el.find("title") if el.tag == "svg" else None
                words = (el.get("aria-label") or el.get("alt") or el.get("title") or (title.text_content() if title is not None else "")).strip()
                if words:
                    break
            if not words:
                marks = " ".join(str(v) for el in cell.iter("svg", "use", "i", "span", "img") for k, v in el.items()
                                 if k in ("class", "id", "href", "src", "data-icon", "name", "{http://www.w3.org/1999/xlink}href", "xlink:href"))
                words = "✓" if _TICK.search(marks) else "✗" if _CROSS.search(marks) else ""
            if words and len(words) < 80:
                for el in list(cell):
                    cell.remove(el)
                cell.text = words

    def _put_streamed_parts_in_place(self) -> None:
        """React sends slow parts of a page at its end, as <div hidden id="S:1">, and a script
        moves them to <template id="B:1"> or, inside another such part, <template id="P:1">."""
        parts = {el.get("id")[2:]: el for el in self.body.xpath(".//div[@hidden and starts-with(@id, 'S:')]")}
        if not parts:
            return
        places = {el.get("id"): el for el in self.body.xpath(".//template[starts-with(@id, 'B:') or starts-with(@id, 'P:')]")}
        for key, part in parts.items():
            place = places.get("P:" + key)
            if place is None:
                place = places.get("B:" + key)
            del part.attrib["hidden"]
            if place is None or any(up is part for up in place.iterancestors()):
                continue
            after = place.getnext()
            while place.get("id").startswith("B:") and after is not None and isinstance(after.tag, str) \
                    and after.get("hidden") is None:  # what the page shows until the part is there
                following = after.getnext()
                _remove(after)
                after = following
            _remove(part)
            place.addprevious(part)

    def _texts_from_noscript(self) -> None:
        """Forums such as Discourse keep the posts in <noscript> for readers without JavaScript."""
        import lxml.html

        places = list(self.body.iter("noscript"))
        if not places:
            return
        rest = sum(_letters(t) for t in self.body.xpath(".//text()[not(ancestor::noscript|ancestor::script|ancestor::style)]"))
        for place in places:
            source = place.text or "" if not len(place) else lxml.html.tostring(place, encoding="unicode", with_tail=False)
            if len(source) < 600:
                continue
            try:
                inner = lxml.html.fragment_fromstring(re.sub(r"</?noscript[^>]*>", "", source), create_parent="main")
            except Exception:
                continue
            for el in list(inner.iter("script", "style")):
                _remove(el)
            if _letters(inner.text_content()) > max(500, rest / 2) and place.getparent() is not None:
                inner.tail = place.tail
                place.getparent().replace(place, inner)

    def _measure(self) -> None:
        self.size: dict = {}
        self.linked: dict = {}
        self.order = list(self.body.iter())
        for el in reversed(self.order):
            own = _letters(el.text)
            inside = 0
            for child in el:
                own += self.size[child] + _letters(child.tail)
                inside += self.linked[child]
            self.size[el] = own
            self.linked[el] = own if el.tag == "a" else inside

    def _main_heading(self):
        found = [h for h in self.body.iter("h1") if self.size[h]]
        shown = [h for h in found if not any(a.tag in ("nav", "footer", "aside", "dialog") for a in h.iterancestors())] or found
        if len(shown) > 1 and self.title:
            for h in shown:
                words = _plain(h.text_content())
                if len(words) > 3 and words in self.title:
                    return h
        return shown[0] if shown else None

    def link_share(self, el) -> float:
        return self.linked[el] / (self.size[el] or 1)

    def drop(self, el, reason: str) -> None:
        size = self.size[el]
        if size:
            self.dropped.append(Dropped(reason, _tag_of(el), size, " ".join(" ".join(el.itertext("*")).split())[:80]))
            linked = self.linked[el]
            for up in el.iterancestors():
                if up not in self.size:
                    break
                self.size[up] -= size
                self.linked[up] -= linked
        _remove(el)

    def wanted(self, reason: str, el) -> bool:
        return bool(self.keep) and reason != "hidden" and any(word in f"{reason} {_tag_of(el)}".lower() for word in self.keep)

    def sweep(self, judge, within=None, share: float = LARGE) -> None:
        """Ask for every part, from the outside in, and leave out the ones with a reason."""
        gone = set()
        whole = self.body if within is None else within
        for el in self.order:
            up = el.getparent()
            if el is self.body:
                continue
            if up is None or up in gone:
                gone.add(el)
                continue
            if up in self.kept:
                self.kept.add(el)
                continue
            if el in self.above or not isinstance(el.tag, str):
                continue
            reason = judge(el)
            if reason and self.wanted(reason, el):
                self.kept.add(el)
                self.kept_parts.append(el)
                continue
            if reason and (self.size[el] <= share * self.size[whole] or reason == CONSENT):
                gone.add(el)
                above, below = el.getprevious(), el.getnext()
                size = self.size[el]
                self.drop(el, reason)
                # A title that has nothing under it any more goes too.
                if size and reason in _TITLE_TOO and above is not None and above.tag in HEADINGS and above not in self.above and not _letters(above.tail) \
                        and (below is None or below.tag in HEADINGS and below.tag <= above.tag):
                    gone.add(above)
                    self.drop(above, reason)
        self.order = [el for el in self.body.iter()]


def _tag_of(el) -> str:
    names = "".join(f' {k}="{" ".join(el.get(k).split())[:60]}"' for k in ("id", "class", "role") if (el.get(k) or "").strip())
    return f"<{el.tag}{names}>"


def _joined(url: str, href: str) -> str:
    try:
        return urljoin(url + ("" if "." in url.rsplit("/", 1)[-1] else "/"), href.strip()).split("#")[0].rstrip("/")
    except ValueError:
        return ""


def _letters(text: str | None) -> int:
    return len("".join(text.split())) if text else 0


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def _remove(el) -> None:
    up = el.getparent()
    if up is None:
        return
    if el.tail:
        before = el.getprevious()
        if before is not None:
            before.tail = (before.tail or "") + el.tail
        else:
            up.text = (up.text or "") + el.tail
        el.tail = None
    up.remove(el)


def _names(el) -> str:
    return f"{el.get('class') or ''} {el.get('id') or ''}".strip()


def _by_kind(page: _Page, hidden: bool = False):
    """Reasons that the element itself states: its tag, its role, that it is not shown."""
    inside = set()
    for el in page.body.iter("main", "article"):
        inside.update(el.iter())
    for el in page.body.xpath(".//*[@role='main']"):
        inside.update(el.iter())
    crowded = {el for el in page.body.iter() if len(el) > 400}  # each part in it would look at all others
    first = next(page.body.iter("header"), None)
    last = next(reversed([el for el in page.body.iter("footer") if page.size[el]]), None)

    def judge(el) -> str | None:
        tag, role = el.tag, (el.get("role") or "").lower()
        if tag in ("select", "textarea"):
            return "form"
        if tag == "nav":
            return "menu"
        if tag == "dialog":
            return "pop-up"
        if role == "tabpanel" or el in page.opened:
            return None  # a reader opens it
        if not hidden and el.getparent() not in crowded and (_one_of_a_row(el) or _price_to_come(el)):
            return None
        if not hidden and el.get("aria-hidden") == "true" and tag not in ("span", "a", "i", "b", "sup", "math", "code"):
            return "hidden"
        if tag in ("span", "a", "b", "i", "em", "strong", "code", "td", "tr", "p", "li") and el.get("hidden") is None \
                and not el.get("style"):
            return None
        if not hidden and (el.get("hidden") is not None or _CSS_HIDDEN.search(el.get("style") or "")):
            if role == "region" or _PANEL.search(_names(el)):
                return None
            return "hidden"
        if role in _ROLES and not (role == "complementary" and el in inside) and not (role == "banner" and el in inside):
            return _ROLES[role]
        if tag == "footer" and not any(a.tag == "blockquote" for a in el.iterancestors()):
            return "footer" if el is last or page.link_share(el) > .5 else None
        if tag == "header" and el not in inside:
            return "page header" if el in page.before or page.heading is None and el is first else None
        if tag == "aside" and not _NOTE.search(_names(el)) and el.find(".//blockquote") is None:
            return "beside the content"
        if tag == "form":
            fields = [f for f in el.iter("input") if (f.get("type") or "text").lower() in _FIELDS]
            if fields and page.size[el] < 1500 and el.find(".//table") is None and el.find(".//h2") is None:
                return "form"
        return None

    return judge


def _covered(el) -> bool:
    return el.get("aria-hidden") == "true" or el.get("hidden") is not None or bool(_CSS_HIDDEN.search(el.get("style") or ""))


def _one_of_a_row(el) -> bool:
    """A slide or a tab: it is hidden while another one like it is shown. A copy of a shown one is not needed."""
    if not _covered(el) or el.getparent() is None or el.tag not in ("li", "tr", "a", "div", "section", "article"):
        return False
    name = (el.get("class") or "").split()[:1]
    others = [k for k in el.getparent() if k.tag == el.tag and k is not el and (k.get("class") or "").split()[:1] == name]
    if not name and el.tag not in ("li", "tr") or len(others) > 200:
        return False
    shown = [k for k in others if not _covered(k)]
    text = el.text_content()
    return bool(shown) and all(k.text_content() != text for k in shown)


def _price_to_come(el) -> bool:
    """A price that the page covers until a script has checked it. No other price stands beside it."""
    if page_price := el.get("aria-hidden") == "true" and _MONEY.search(el.text_content()[:120]):
        up = el.getparent()
        page_price = len(el.text_content()) < 120 and up is not None and len(_MONEY.findall(up.text_content())) \
            <= len(_MONEY.findall(el.text_content()))
    return bool(page_price)


_PARTS = frozenset("div section ul ol form p table dl details center fieldset li article header".split())


def _by_name(page: _Page):
    """Reasons from the names that the site's own code gives to a part."""

    def judge(el) -> str | None:
        if el.tag not in _PARTS:
            return None
        names = _names(el)
        if page.manual or el.tag == "section" or "sect" in (el.get("class") or ""):  # there an id is the title of the section
            names = el.get("class") or ""
        if not names or len(names) > 600:
            return None
        if _CONSENT.search(names):
            return CONSENT
        if _POSTER.search(names) and page.size[el] < 1500:
            return "about the poster"
        if _OVERLAY.search(names):
            return "pop-up"
        found = _BESIDE.search(names)
        if found and "pag" in found[0].lower() and page.size[el] > 400:
            return None
        if found and _POPUP.search(found[0]) and "cart" not in names.lower() and page.link_share(el) < .3 \
                and len(_MONEY.findall(el.text_content()[:2000])) > 2:
            return None  # the prices for larger amounts
        if found and not (_POPUP.search(found[0]) and _OPENED.search(names)):
            return f"named {found[0].strip(' -_')!r}"
        return None

    return judge


def _controls(page: _Page):
    """Words to press, such as "Share" or "Add to cart", that stand alone."""

    def judge(el) -> str | None:
        if el.tag in ("td", "th", "dt", "dd", "code", "pre") or el.tag in HEADINGS or not 0 < page.size[el] < 24:
            return None
        if not _CONTROL.fullmatch(el.text_content().strip()):
            return None
        up = el.getparent()
        if up.tag in ("td", "th", "dt", "dd", "code", "pre", "strong", "em", "kbd") or up.tag in HEADINGS \
                or _letters(up.text) or any(_letters(child.tail) for child in up):
            return None  # a word in a sentence
        return "a control"

    return judge


def _tells(el) -> bool:
    """Links that say something: "Genre: Action, Adventure", or a price."""
    labels = [b for b in el.iter("b", "strong", "dt", "th", "span", "div") if len(b) == 0 and (b.text or "").strip().endswith(":")]
    return len(labels) > 1 or bool(_MONEY.search(el.text_content()))


def _menus(page: _Page):
    """Lists of short links: named as a menu, or standing before the title of the page."""
    links: dict = {}
    own = set()  # parts with a link to this very page, as the menu of a site has
    for el in reversed(page.order):
        links[el] = 1 if el.tag == "a" else sum(links.get(child, 0) for child in el)
        if el in own or el.tag == "a" and "#" not in (el.get("href") or "#") and page.url \
                and _joined(page.url, el.get("href")) == page.url:
            own.update((el, el.getparent()))
    def judge(el) -> str | None:
        if 0 < links[el] < 4 and el.tag in _PARTS and page.size[el] < 200 and page.link_share(el) > .95 \
                and _TURN.match(el.text_content()):
            return "links to the pages before and after"
        if el.tag not in _PARTS or el.tag == "article" or links[el] < 3 or page.link_share(el) < .6:
            return None
        if el in own and links[el] > 7 and page.link_share(el) > .9:
            return "a menu with this page in it"
        if page.linked[el] / links[el] > MENU_WORDS:
            return None
        found = _MENU.search(_names(el))
        if found and not _tells(el):
            return f"named {found[0].strip(' -_')!r}, only links"
        if el in page.before and links[el] > 3:
            return "links before the title"
        return None

    return judge


def _by_title(page: _Page):
    """Parts under a title of their own such as "Related products"."""
    first: dict = {}
    for el in reversed(page.order):
        if not isinstance(el.tag, str) or not page.size[el]:
            continue
        if el.tag in HEADINGS or el.tag in ("p", "strong", "span", "b"):
            if page.size[el] < 80:
                first[el] = el
                continue
        if _letters(el.text):
            continue
        for child in el:
            if isinstance(child.tag, str) and page.size.get(child):
                if child in first:
                    first[el] = first[child]
                break

    def judge(el) -> str | None:
        if el.tag not in ("div", "section", "ul", "article") or el not in first or first[el] is el:
            return None
        title = first[el]
        if page.size[el] < 2 * page.size[title] and page.link_share(el) < .5:
            return None  # the title alone in its box
        if page.manual and page.link_share(el) < .5:
            return None
        text = title.text_content().strip()
        if title.tag not in HEADINGS and len(text.split()) < 2:
            return None  # "Recommended" on a price card
        return f"titled {' '.join(text.split())[:40]!r}" if _MORE.match(text) else None

    return judge


_COMMENTS = re.compile(r"(?!(?:no|has|with|hide|show|is|allow)-)(?:[a-z]+[-_]+){0,3}comments?(?:[-_]*(?:list|section|area|thread|wrapper|wrap|container|"
                       r"block|box|content|feed|root|app|holder))?|respond|disqus\w*|livefyre\w*|viafoura\w*|fb-comments", re.I)


def _after_the_story(page: _Page):
    """On the page of one story: what readers wrote under it, and the stories that follow."""
    own = next((up for up in page.heading.iterancestors("article")), None) if page.heading is not None else None
    said = [el for el in page.order if el not in page.above and el not in page.before and isinstance(el.tag, str)
            and el.tag in _PARTS and page.size.get(el) and any(_COMMENTS.fullmatch(n) for n in [el.get("id") or "", *_classes(el)])]
    outer = set(said)
    said = {el for el in said if not any(up in outer for up in el.iterancestors())}
    if page.size[page.body] - sum(page.size[el] for el in said) < 600:
        said = set()  # the page is a discussion

    def judge(el) -> str | None:
        if el in said:
            return "comments"
        if own is not None and el.tag == "article" and el not in page.before and own not in set(el.iterancestors()):
            return "another story"
        return None

    return judge


def _more_outside(page: _Page, region) -> bool:
    """True when the page goes on after the part it marks, with titles and text of its own."""
    if page.size[region] > .6 * page.size[page.body]:
        return False
    inside = set(region.iter())
    titles = [h for h in page.body.iter(*HEADINGS[1:4]) if h not in inside and h not in page.before and page.size.get(h)]
    text = sum(page.size[p] - page.linked[p] for p in page.body.iter("p", "li", "td", "dd") if p not in inside and p in page.size
               and not any(up.tag in ("li", "td", "dd") for up in p.iterancestors()))
    return len(titles) > 2 and text > 1500


def _region(page: _Page):
    """The one element that a page marks as its content."""
    total = page.size[page.body] or 1
    for path in (".//main", ".//*[@role='main']", ".//article"):
        found = page.body.xpath(path)
        found = [el for el in found if not any(a in found for a in el.iterancestors())]
        if len(found) == 1 and page.size[found[0]] > REGION * total and not _more_outside(page, found[0]) and (page.heading is None or found[0] in page.above
                                                                        or page.size[found[0]] > .8 * total):
            return found[0]
    return page.body


def _lists_pages(region) -> bool:
    titles = [h for h in region.iter(*HEADINGS[1:]) if h.text_content().strip()]
    linked = sum(1 for h in titles if any(not (a.get("href") or "#").startswith("#") for a in h.iter("a"))
                 or any(up.tag == "a" for up in h.iterancestors()))
    return linked >= 5 and linked > .6 * len(titles)


def read(doc, url: str | None = None, hidden: bool = False, keep: tuple[str, ...] = (), story: bool = False) -> Reading:
    """The content of a parsed page as Markdown. Changes the document.

    hidden=True keeps the parts that the page itself does not show. keep=("footer",) keeps the
    parts that would be left out with that word in the reason or in the tag, see Reading.dropped."""
    base = doc.find(".//base[@href]")
    base = base.get("href") if base is not None else None
    page = _Page(doc, url or "", keep)
    for judge in (_by_kind(page, hidden), _by_name(page), _by_title(page)):
        page.sweep(judge)
    if story:
        page.sweep(_after_the_story(page), share=1)
    region = page.body if any(word in "outside the main part" for word in page.keep) else _region(page)
    page.sweep(_menus(page), region, share=.35)
    page.sweep(_controls(page), region, share=.05)
    if region is not page.body:
        rest = page.size[page.body] - page.size[region]
        if rest:
            page.dropped.append(Dropped("outside the main part", f"not in <{region.tag}>", rest, ""))
    inside = set(region.iter())
    beside = [el for el in page.kept_parts if el not in inside]
    for part in (region, *beside):
        square_tables(part)
    text = Writer(url, base).write(region)
    if region is not page.body and page.heading is not None and page.heading not in set(region.iter()):
        text = f"# {' '.join(page.heading.text_content().split())}\n\n{text}"
    text = "\n\n".join(filter(None, [text, *(Writer(url, base).write(el) for el in beside)]))
    return Reading(text, page.dropped, page.manual, _lists_pages(region), region is not page.body and page.heading is not None,
                   len(page.kept_parts))
