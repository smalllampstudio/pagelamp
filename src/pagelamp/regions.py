"""Decide which parts of a web page are its content.

The page is taken as a tree and whole parts are left out: menus, footers, pop-ups, "you may also
like". Every part left out is recorded with the reason, see Reading.dropped. A part is never left
out when it holds the main heading or a large share of the text, and when little is left at the
end, the whole page is given instead. writer.py turns what is left into Markdown.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import islice
from urllib.parse import urljoin

from .hidden import looks_like_instruction
from .tables import code_tables, square_tables
from .writer import CONTROL as _CONTROL, HEADINGS, NEVER, SELF_LINKS, Writer, _MONEY, _READER_ONLY, _classes

LARGE = 0.45  # a part with this share of the text is content, whatever its name
REGION = .35  # share of the text a <main> or <article> must hold to stand for the page
CONSENT = "cookie notice"
OWN_MENU = "a menu with this page in it"
BEFORE_TITLE = "links before the title"
LEAST = 250  # characters; with less than this the page is read whole

_WORD = r"(?:^|[-_\s])(?:%s)(?:$|[-_\s])"
# Names that sites give to parts beside the content.
_BESIDE = re.compile(_WORD % (
    r"related(?:[-_]\w+)?|related(?:products|posts|articles|items|content|topics)|recommend(?:ed|ations?|er)?|"
    r"also-?(?:like|bought|viewed)\w*|up-?sells?|cross-?sells?|similar(?:[-_]\w+)?|recently-?viewed|"
    r"cookies?(?:[-_]\w+)?|modals?|pop-?ups?|lightbox|drawer|off-?canvas|toasts?|snackbar|newsletters?|subscri(?:be|ption-?form)|"
    r"share|sharing|share[-_](?:\w+)|social(?![-_]?proof)(?:-?\w+)?|sharedaddy|breadcrumbs?|mega-?menu|nav-?bar|site-?(?:header|footer|nav)|"
    r"widget-?area|mini-?cart|cart-?drawer|skip-?links?|login|sign-?in|sign-?up|announcement(?!s)\w*|top-?bar|promo-?bar|"
    r"back-?to-?top|advert(?:s|ising|isements?)?|ad-?(?:slot|unit|container|wrapper)|sponsored|outbrain|taboola|"
    r"pagination|pager|prev-?next|post-?navigation|feedback|edit-?this-?page|page-?edit|author-?(?:box|bio)")
    + r"|(?:^|\s)(?:ads?|(?:site|page|main|global|app|wrapper)?[-_]?footer(?:[-_]\w+)*)(?:\s|$)", re.I)
# Names that also stand for content, such as a restaurant's menu: only with little besides links.
_MENU = re.compile(_WORD % r"(?:side|main|top|sub|mega|mobile|local|global|root|page|doc|docs|left|right|sec|footer|header)?-?"
                           r"(?:menu|nav|navigation|bar|toolbar|toc|dropdown(?:-?(?:panel|content|list))?|tagcloud|links|categories|filters?|facets?|rail)", re.I)
_CONSENT = re.compile(r"(?:^|[\s_-])(?:cookies?|consent|gdpr)[\s_-]?(?:banner|notice|bar|pop-?up|dialog|modal|overlay|wall|message|prompt|sdk|"
                      r"container|law|settings|preferences)(?:$|[\s_-])|onetrust|cookiebot|usercentrics|(?:^|\s)cmp-uc|cc-window|cookieconsent|(?:^|\s)ot-sdk-", re.I)
_OVERLAY = re.compile(r"(?=.*(?:^|\s)(?:p-)?fixed(?:\s|$)).*(?:^|\s)inset-0(?:\s|$)", re.S)
_OTHER_THINGS = re.compile(r"titled .(?:related|similar|recommended|more like|you (?:may|might)|customers|people also|(?:your )?recently viewed|frequently)", re.I)
_CHOICES = re.compile(r"select-?menu|dropdown", re.I)
_CONTENTS = re.compile(r"(?:^|[\s_-])(?:toc|contents|chapters|sitemap|glossary|alphabet\w*|a-?z)(?:$|[\s_-])", re.I)
_SIDE = re.compile(r"side-?_?(?:bar|nav|menu)|nav-?_?(?:bar|menu|side|tree)|(?:doc|book|main|site)s?-?_?(?:nav|menu)|(?:^|\s)nav(?:igation)?(?:\s|$)", re.I)
_LEGAL = re.compile(r"\bterms\b|privacy|polic(?:y|ies)|conditions|cookies?\b|\bagb\b|datenschutz|mentions légales|condiciones|condizioni|利用規約|条款|條款", re.I)
_POPUP = re.compile(r"modal|pop|drawer|canvas|lightbox", re.I)
_OPENED = re.compile(r"detail|descri|spec|measure|dimension|ingredient|material|faq", re.I)
# What forum software puts beside every post.
_POSTER = re.compile(r"(?:^|\s)(?:signature|message-signature|sig|-flair|postprofile|message-userExtras|message-userTitle|"
                     r"message-avatar|userBanner|cAuthorPane_info|ipsComment_badges|user-?(?:stats|extras|badges?)|author-?stats|"
                     r"poster_info|postbit_?(?:userinfo|postcount|stats)?|user-gravatar\d+|gravatar-wrapper-\d+|post-menu)(?:\s|$)", re.I)
_POST = re.compile(r"post|message|comment|reply|topic|thread", re.I)
_BACK = r"(?:prev(?:ious)?|older|newer|zurück|vorherige[rs]?|précédent|anterior)"
_ON = r"(?:next|weiter|nächste[rs]?|suivant|siguiente|próximo|seguinte)"
# "Previous: Pods Next: Ingress", "Next page", "← Pods"; not "Next steps", a link of the text
_TURN = re.compile(rf"\s*(?:(?:[‹←]|«(?![^«]*»))\s*\w|«\s*(?:\w+\s+)?{_BACK}\b[^«]*»\s*$|{_BACK}\b.*\b{_ON}\b|(?:{_BACK}|{_ON})\s*(?:[:→»›]|(?:page|post|article|chapter|topic)\b))", re.I | re.S)
_PRICE = re.compile(r"[$€£¥₹₽₩]\s?(?!0[.,]00)\d|\d\s?(?:[€₽₩]|kr\b|zł)")
_TITLE_TOO = ("form", "a control", "named 'feedback'")
_PRESSED = re.compile(r"btn|button|share|social|copy|toggle|action|trigger|cta|tool", re.I)
# Words to press that are as often the name of a function, a key or a command.
_ALSO_NAMES = re.compile(r"\W*(?:share|quote|report|like|follow|save|print|edit|flag|top|cite|permalink|parent|compare|expand|collapse|close|open|menu|search|"
                         r"login|register|previous|prev|next|submit|cancel|apply|clear|clear all|reset|filter|sort|sort by|copy|copy code|reply)\W*", re.I)
_BLOCKY = frozenset("div p li section article header footer aside nav ul ol table tr td th dt dd dl form body main h1 h2 h3 h4 h5 h6 pre figure".split())
MENU_WORDS = 25  # letters per link; the links of a menu are shorter than titles
_NOTE = re.compile(r"note|tip|callout|admonition|warning|caution|danger|important|hint|info|aside", re.I)
_CELLS = ("cell", "gridcell", "rowheader", "columnheader")
_ROLES = {"navigation": "menu", "dialog": "pop-up", "alertdialog": "pop-up", "banner": "page header",
          "contentinfo": "footer", "search": "search", "complementary": "beside the content", "menu": "menu",
          "menubar": "menu", "toolbar": "menu"}
# Titles of parts that send a reader on to other things. The first kind says nothing else; the second is
# also how a section of the text can begin ("Related work"), so there the part must not be sentences.
_THINGS = r"(?:posts?|articles?|products?|items?|stories|content|topics?|links|news|videos?|searches|questions|threads|pages|books|games|jobs|recipes|resources)"
_MORE = re.compile(
    rf"\W*(?:(?:related|similar|recommended|popular|trending|latest|recent|most (?:popular|read|viewed)) {_THINGS}|more (?:posts|articles|products|items|stories|news|videos)|"
    r"you (?:may|might)(?: also)? (?:like|enjoy|be interested)\b.*|(?:discover |read |see |view |explore |shop )?more (?:from|like|to (?:read|explore|love|discover))\b.*|"
    r"read (?:more|next)|also (?:in|from)|recommended(?: for you| reading)?|recommendations(?: for you)?|customers (?:also|who)\b.*|people also\b.*|"
    r"(?:your )?recently viewed\b.*|frequently bought\b.*|trending(?: now)?|popular(?: now)?|most (?:popular|read|viewed)|about the author|leave a (?:comment|reply|review)|"
    r"was this (?:page|article|helpful)\b.*|(?:ähnliche|weitere|verwandte) (?:artikel|produkte|beiträge|themen)|das könnte (?:sie|dich|ihnen|dir)\b.*|kunden (?:kauften|die)\b.*|"
    r"zuletzt angesehen\w*|articles? (?:similaires|liés|connexes)|vous aimerez\b.*|à lire aussi|dans la même\b.*|produits (?:similaires|associés)|"
    r"(?:artículos|productos|noticias) relacionad[oa]s|(?:también )?te puede interesar|también te puede\b.*|articoli correlati|potrebbe(?:ro)? interessarti\b.*|"
    r"prodotti correlati|(?:artigos|produtos) relacionados|você também\b.*|gerelateerde?\b.*|anderen bekeken\b.*|relaterade\b.*|"
    r"(?:こちらも)?おすすめ(?:の?(?:商品|記事|アイテム|製品|動画))?|関連(?:する)?(?:記事|商品|製品|リンク|動画|ニュース|コンテンツ|キーワード)|(?:相关|相關|推荐|推薦|热门|熱門)"
    r"(?:文章|产品|產品|商品|阅读|閱讀|推荐|推薦|内容|內容|新闻|新聞|视频|影片|链接|連結)?|관련 ?(?:글|상품|기사|뉴스|콘텐츠)|похожие\b.*|читайте также|с этим товаром\b.*)\W*", re.I | re.S)
_MORE_LIKELY = re.compile(
    r"\W*(?:related|similar|recommended|recommendations|popular|trending|most (?:popular|read|viewed)|more (?:in|on|posts|articles|products|stories)|also in|"
    r"latest (?:news|posts|articles|stories)|recent posts|table of contents|on this page|in this article|quick links|auf dieser seite)\b", re.I)
_ADVERTS = re.compile(r"\W*(?:more (?:from|like)\b|about the author|leave a |was this |.*\b(?:you|customers|people (?:also|who)|sponsored|promoted|partners?|web)\b|(?:popular|trending|most \w+|latest|recent) (?:stories|articles|posts|news|videos|products|items))", re.I)
_BADGE = re.compile(r"\W*(?:our |most )?(?:recommend(?:ed|ations)|popular|trending|most (?:read|viewed)|best ?sellers?|best value)(?: (?:plan|choice|package|option|tier|pick|deal|bundle|offer))?\W*", re.I)
_PER_MONTH = re.compile(r"[$€£¥₹]\s?\d.{0,40}?(?:/|\bper\b|\ban?\b|\beach\b)\s?(?:mo\b|month|year|yr\b|user|seat|member|editor|hour|hr\b|week|person|agent)"
                        r"|\bbilled (?:monthly|annually|yearly)|\bper (?:month|year|user|seat)\b|pro (?:monat|jahr|nutzer)|par (?:mois|an|utilisateur)\b"
                        r"|(?:al|por|/) ?(?:mes|mês|año|ano|mese|usuario)\b|[/／]\s?(?:月|年)|月額|每月|월", re.I | re.S)
_NEWEST = re.compile(r"\W*(?:more|latest|recent) (?:news|stories|articles|posts|videos)\W*", re.I)
_ASKS = re.compile(
    r"\W*(?:share(?: (?:this|on|via|it))?(?: (?:post|article|page|story|product|with friends))?|sign up(?: (?:for|to) (?:our|the|get|receive)\b.*)?|"
    r"subscribe(?: (?:to (?:our|the)|for|now|today)\b.*)?|(?:our |the )?newsletter\b.*|join (?:our|the) (?:newsletter|community|mailing|list|conversation|discussion)\b.*|"
    r"follow us\b.*|stay (?:in touch|connected|up)\b.*|need (?:more )?help)\W*", re.I | re.S)
_PANEL = re.compile(r"tab(?!le)|panel|accordion|collaps|expand|toggle|details|answer|faq|content|spec|description", re.I)
_OPENER = re.compile(r"toggle|question|trigger|accordion|read-?more|show-?more|faq|(?:^|[\s_-])(?:q|head(?:er|ing)?|title)(?:$|[\s_-])", re.I)
_UNFOLD = re.compile(r"\W*(?:(?:see|view|show|compare|explore) (?:what.s|(?:all |the |key )?(?:features|details|benefits|specs))|(?:show |see |view |reveal )?(?:the )?(?:answers?|solutions?|hints?|explanation|spoiler|lösung|antwort|réponse|respuesta|答え|答案)\b|(?:read|show|see|view|learn) (?:more|all|full)|more|expand|mehr|weiterlesen|lire la suite|voir plus|leer más|ver más|"
                     r"leggi (?:di più|tutto)|leia mais|もっと見る|続きを読む|展开|展開|查看更多|더 ?보기)", re.I)
_TABS = re.compile(r"(?:^|[\s_-])(?:tabs?|tab-?(?:content|panels?|group)|accordion|faqs?)(?:$|[\s_-])", re.I)
# What a form or a shop says later, after a click.
_MESSAGE = re.compile(r"error|success|message|alert|status|notice|loading|spinner|valid|confirm|thank", re.I)
_MESSAGE_ID = re.compile(r"(?:\w+[-_])?(?:error|success|message|alert|status|notice|loading|spinner|thank-?_?(?:you|s))s?(?:[-_]?(?:message|msg|text|box|wrap(?:per)?|container))?", re.I)
_INLINE = frozenset(("span", "a", "i", "b", "sup", "math", "code"))
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_CSS_HIDDEN = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_UNSEEN_WORDS = ".//*[contains(@class,'only') or contains(@class,'hidden') or contains(@class,'Hidden') or contains(@class,'reader')]"
_TICK = re.compile(r"(?:^|[-_/#\s])(?:check(?:ed|mark)?|tick|yes|included|available)(?:$|[-_.\s])", re.I)
_TICK_ICON = re.compile(r"check|done|done all|check (?:circle|box|small)(?: outline)?|task alt|verified")
_CROSS_ICON = re.compile(r"close|cancel|clear|remove|block|highlight off|not interested|do not disturb(?: on)?")
_CROSS = re.compile(r"(?:^|[-_/#\s])(?:x-?mark|cross|times|close|no|not-?(?:included|available)|unavailable|minus|dash)(?:$|[-_.\s])", re.I)
_FIELDS = {"text", "email", "tel", "password", "search", "url", "date", "number"}


@dataclass
class Dropped:
    reason: str
    where: str  # <nav class="main-menu">
    chars: int
    text: str  # how it starts
    sample: str = ""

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
        self.code: set = set()  # code, names of functions, and all in them
        self.front = bool(re.fullmatch(r"https?://[^/?#]+/?(?:[a-z]{2}(?:[-_][a-z]{2})?(?:/|$)){0,2}(?:(?:shop|store|blog|news|home|main|start|startseite|accueil|inicio|magazine|index|help|support)(?:\.\w+)?/?)?", self.url, re.I)
                          or re.fullmatch(r"https?://[^/?#]+/[a-z]{3,15}/?", self.url, re.I) and _lists_pages(self.body) and not _tells_a_story(self.body))  # or of a part of it
        self.index: set = set()  # lists of links that are the page, and all in them
        self.clean: set = set()  # covered parts that were looked through and stay
        self.open_text: dict = {}  # part -> its words that are not covered
        self.items: dict = {}  # item of a list -> it has words that are not covered
        self._open_templates()
        self._free_what_a_drawing_swallowed()
        self._one_width()
        self._tables_of_boxes()
        self._name_the_marks_in_tables()
        self._put_streamed_parts_in_place()
        self._texts_from_noscript()
        for el in self.body.xpath(".//*[contains(@class, 'material-icons') or contains(@class, 'material-symbols')][not(*)]"):
            words, block = _plain(el.text or "").replace("_", " "), next((up for up in el.iterancestors() if up.tag in _BLOCKY or up.tag in ("a", "button")), None)
            mark = "✓" if _TICK_ICON.fullmatch(words) else "✗" if _CROSS_ICON.fullmatch(words) else ""
            if mark and block is not None and (block.tag in ("td", "th", "li", "dd", "dt", "p") or block.tag == "div" and mark == "✓"):
                el.tag, el.text = "span", mark  # a plan has this or has it not
            else:
                _remove(el)  # "content_copy", the name of a picture
        for el in self.body.xpath(".//div[contains(@class, 'sourcecode') or contains(@class, 'source-code')][not(*)]"):
            if (el.text or "").strip().count("\n") > 1 and (re.search(r"\n(?: {2}|\t)\s*\S", el.text) or len(re.findall(r"[{}();=<>]", el.text)) > 3 or max(map(len, el.text.splitlines())) < 100):
                el.tag = "pre"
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
        self.about: set = set()  # boxes that open over the page and tell more about the thing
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

    def is_a_copy(self, el, text: str) -> bool:
        """The slides of a banner once more, the table for small screens: the same words stand open right beside it,
        or in the covered part before it. The same answer to another question is not a copy."""
        text, up = "".join(text.split()), el.getparent()
        if len(text) < 6:
            return False
        before = el.getprevious()
        if before is not None and before.tag == el.tag and before.get("class") == el.get("class") and "".join(before.text_content().split()) == text:
            return True
        # An answer has its question above it; without one, the same words anywhere on the page will do.
        own = before is not None and not _covered(before) and (before.tag in HEADINGS or before.tag != el.tag or before.get("class") != el.get("class"))
        if own and len(text) < 12:
            return False
        near = up if own else self.body
        if near not in self.open_text:
            self.open_text[near] = _open_words(near) if len(self.open_text) < 500 else ""  # each look takes time
        return text in self.open_text[near]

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

    def _open_templates(self) -> None:
        """The inside of a web component stands in a <template>; some shops keep the whole product in one."""
        titled = any(not any(up.tag == "template" for up in el.iterancestors()) for el in self.body.iter("h1", "main"))
        for el in list(self.body.iter("template")):
            slot = any(str(k).startswith(("#", "v-slot")) and not re.search(r"loading|error|empty|fallback|placeholder|skeleton|activator", str(k)) for k in el.keys()) and "{{" not in el.text_content()  # an answer in a Vue page
            if slot or el.get("shadowrootmode") or not titled and el.find(".//h1") is not None and el.find(".//main") is not None:
                el.tag = "div"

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

    def _one_width(self) -> None:
        """Framer prints a part once for every width of the screen; keep the width that shows most."""
        for up in dict.fromkeys(el.getparent() for el in self.body.xpath(".//*[contains(@class, 'ssr-variant')]")):
            shut = {el: {name for name in _classes(el) if name.startswith("hidden-")} for el in up if isinstance(el.tag, str) and "ssr-variant" in _classes(el)}
            widths = dict.fromkeys(name for el, names in shut.items() for name in sorted(names))
            if widths:
                shown = max(widths, key=lambda width: sum(len(el.text_content()) for el, names in shut.items() if width not in names))
                told = {_plain(text) for el, names in shut.items() if shown not in names for text in el.itertext()}
                for el in [el for el, names in shut.items() if shown in names]:
                    _drop_what_is_told(el, told)

    def _tables_of_boxes(self) -> None:
        """A table made of <div role="row">, as price lists often are."""
        titles: dict = {}  # number of cells -> the names of the columns, which can stand in a part of their own
        for row in self.body.xpath(".//div[@role='row']"):
            cells = [el for el in row.iter("div", "span") if (el.get("role") or "") in _CELLS]
            if len(cells) > 1 and any(cell.getparent() is not row for cell in cells) and not any(set(cell.iterancestors()) & set(cells) for cell in cells) \
                    and sum(_letters(cell.text_content()) for cell in cells) == _letters(row.text_content()):
                row[:] = cells
                row.text = None
        for row in self.body.xpath(".//div[@role='row']"):
            if len(row) > 1 and all(cell.get("role") == "columnheader" for cell in row):
                titles[len(row)] = [" ".join(cell.text_content().split()) for cell in row]
        for box in list(self.body.iter("div", "section")):
            run: list = []
            for row in [*box, None]:
                if row is not None and row.tag == "div" and row.get("role") == "row" and len(row) > 1 and (not run or len(row) == len(run[0])):
                    run.append(row)
                    continue
                if len(run) > 2 and all(cell.tag in ("div", "span") for r in run for cell in r):
                    table = box.makeelement("table")
                    run[0].addprevious(table)
                    if run[0][0].get("role") == "rowheader" and titles.get(len(run[0])):
                        head = table.makeelement("tr")
                        for name in titles[len(run[0])]:
                            head.append(head.makeelement("th"))
                            head[-1].text = name
                        table.append(head)
                    for r in run:
                        r.tag = "tr"
                        r.attrib.pop("class", None)
                        for cell in r:
                            cell.tag = "th" if r is run[0] and cell.get("role") == "columnheader" else "td"
                        r.tail = None
                        table.append(r)
                run = []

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
            if looks_like_instruction(words):
                words = ""
            for el in cell.iter("svg", "img", "i", "span", "input", "div") if not words else ():
                title = el.find("title") if el.tag == "svg" else None
                words = (el.get("aria-label") or el.get("alt") or el.get("title") or (title.text_content() if title is not None else "")).strip()
                if looks_like_instruction(words):
                    words = ""  # only a machine would read it
                if words:
                    break
            if not words:
                marks = " ".join(str(v) for el in cell.iter("svg", "use", "i", "span", "img", "div")
                                 if el.tag != "div" or len(el) == 0 and "icon" in (el.get("class") or "").lower() for k, v in el.items()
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
            for el in list(inner.iter()):  # a reader with JavaScript does not see any of this
                if isinstance(el.tag, str) and el.tag in _BLOCKY and not any(isinstance(k.tag, str) and k.tag in _BLOCKY for k in el) \
                        and looks_like_instruction(el.text_content()):
                    _remove(el)
            if _letters(inner.text_content()) > max(500, rest / 2) and place.getparent() is not None:
                inner.tail = place.tail
                place.getparent().replace(place, inner)

    def _measure(self) -> None:
        self.size: dict = {}
        self.linked: dict = {}
        self.prose: dict = {}  # letters in sentences: running text outside links, longer than a title
        runs: dict = {}
        self.order = list(self.body.iter())
        for el in reversed(self.order):
            own = run = _letters(el.text)
            inside = prose = 0
            for child in el:
                after = _letters(child.tail)
                own += self.size[child] + after
                inside += self.linked[child]
                prose += self.prose[child]
                run += after
                if child.tag not in _BLOCKY:
                    run += runs[child]
            self.size[el] = own
            self.linked[el] = own if el.tag == "a" else inside
            runs[el] = 0 if el.tag == "a" else run
            if el.tag in _BLOCKY and run >= 20 and (run >= 60 or _CJK.search(el.text_content()[:400])):
                prose += run
            self.prose[el] = 0 if el.tag == "a" else prose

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
            text = " ".join(" ".join(el.itertext("*")).split())
            self.dropped.append(Dropped(reason, _tag_of(el), size, text[:80], text[:400]))
            linked, prose = self.linked[el], self.prose[el]
            for up in el.iterancestors():
                if up not in self.size:
                    break
                self.size[up] -= size
                self.linked[up] -= linked
                self.prose[up] -= prose
        _remove(el)

    def _long_menu(self, el, reason: str) -> bool:
        """The menu beside a page can be longer than its text, and so can the list of other products under it.
        Links inside the main part are not such a menu."""
        if reason.startswith("titled"):
            return bool(_OTHER_THINGS.match(reason))
        if reason.startswith("named") and self.link_share(el) > .95 and _CHOICES.search(_names(el)):
            return True
        return (reason in ("menu", "beside the content") or reason.startswith("named") and bool((_MENU if el in self.before else _SIDE).search(_names(el)))) \
            and self.link_share(el) > .7 and next(el.iter("article", "main"), None) is None \
            and (el in self.before or re.search(r"side-?bar", _names(el), re.I) or not any(up.tag in ("main", "article") or up.get("role") == "main" for up in el.iterancestors()))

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
            if up in self.code:
                self.code.add(el)
                continue  # every word of it counts
            if el.tag in ("pre", "code", "dt"):
                self.code.add(el)
            if el in self.above or not isinstance(el.tag, str):
                continue
            reason = judge(el)
            if up in self.index:
                self.index.add(el)
                if reason in (OWN_MENU, BEFORE_TITLE) or reason and reason.endswith("only links"):
                    reason = None  # a chapter in the list of all chapters
            if reason and self.wanted(reason, el):
                self.kept.add(el)
                self.kept_parts.append(el)
                continue
            if reason and (self.size[el] <= share * self.size[whole] or reason == CONSENT
                           or reason == "pop-up" and self.size[whole] - self.size[el] > 4 * LEAST
                           and _LEGAL.search(f"{_names(el)} {' '.join(el.text_content()[:300].split())[:80]}")
                           or self._long_menu(el, reason) and self.prose[whole] - self.prose[el] >= LEAST):
                gone.add(el)
                above, below = el.getprevious(), el.getnext()
                size = self.size[el]
                self.drop(el, reason)
                # A title that has nothing under it any more goes too.
                on = up.getnext()  # "Our bestsellers", "See more", and the books in the next box
                if size and reason in _TITLE_TOO and not (below is None and reason == "a control" and on is not None and self.size.get(on) and on.tag not in HEADINGS) and above is not None and above.tag in HEADINGS and above not in self.above and not _letters(above.tail) \
                        and (below is None or below.tag in HEADINGS and below.tag <= above.tag):
                    gone.add(above)
                    self.drop(above, reason)
            elif reason and _CONTENTS.search(f"{_names(el)} {' '.join(_names(k) for k in list(el)[:9])}"):
                self.index.add(el)
        self.order = [el for el in self.body.iter()]


def _tag_of(el) -> str:
    names = "".join(f' {k}="{" ".join(el.get(k).split())[:60]}"' for k in ("id", "class", "role") if (el.get(k) or "").strip())
    return f"<{el.tag}{names}>"


def _joined(url: str, href: str) -> str:
    try:
        return urljoin(url + ("" if "." in url.rsplit("/", 1)[-1] else "/"), href.strip()).split("#")[0].rstrip("/")
    except ValueError:
        return ""


_SECOND_LEVEL = frozenset("co com org net ac gov edu or ne go gob gouv nom ltd plc sch nhs".split())
_SHARED_HOSTS = re.compile(r"(?:github|gitlab|readthedocs|bitbucket)\.io|(?:blogspot|wordpress|substack|tumblr|medium|squarespace|wixsite|weebly|neocities)\.\w+|(?:pages|workers)\.dev|"
                           r"(?:netlify|vercel|web|herokuapp|firebaseapp)\.(?:app|com)")


def _host(href: str | None) -> str:
    """example.com for news.example.com, example.co.uk for www.example.co.uk"""
    found = re.match(r"\s*(?:https?:)?//([^/?#:]+)", href or "", re.I)
    parts = found[1].lower().split(".") if found else []
    shared = len(parts) > 2 and (len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL or parts[-1] == "gov" and len(parts[-2]) == 2 or _SHARED_HOSTS.fullmatch(".".join(parts[-2:])))
    return ".".join(parts[-3 if shared else -2:])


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
    names = el.get("class") or ""
    if ":" in names:  # "tablet:mt-4" is a rule of style, not a name
        names = " ".join(name for name in names.split() if ":" not in name)
    if "hentry" in names or "type-post" in names or "status-publish" in names:  # WordPress names the topics of a story
        names = " ".join(name for name in names.split() if not name.startswith(("tag-", "category-")))
    return f"{names} {el.get('id') or ''}".strip()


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
        if tag == "dialog" and not _holds_a_table(el) and el not in page.about:
            return "pop-up"
        if role == "tabpanel" or el in page.opened:
            return None  # a reader opens it
        if not hidden and el.getparent() not in crowded and (_one_of_a_row(el) and not page.is_a_copy(el, el.text_content()) or _price_to_come(el)):
            return None
        if not hidden and el.get("aria-hidden") == "true" and tag not in _INLINE:
            return None if _to_open(page, el, el.getparent() not in crowded) else "hidden"
        if tag in ("span", "a", "b", "i", "em", "strong", "code", "td", "tr", "p", "li") and el.get("hidden") is None \
                and not el.get("style"):
            return None
        if not hidden and (el.get("hidden") is not None or _CSS_HIDDEN.search(el.get("style") or "")):
            return None if _to_open(page, el, el.getparent() not in crowded) else "hidden"
        if role == "dialog" and (_holds_a_table(el) or el in page.about):
            return None
        if role == "contentinfo" and tag != "footer" and page.link_share(el) < .5 and page.body.xpath("count(.//*[@role='contentinfo'])") > 2:
            return None  # said of every part of a page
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
    return el.get("aria-hidden") == "true" or _unseen(el)


def _to_open(page: _Page, el, alone: bool) -> bool:
    """A covered part that a reader opens to go on reading: a tab, the answer under its question, the rest of a text
    behind "Read more", the table of sizes. The one rule for everything that a page hides; alone: look at what stands around it."""
    size, names, up, text = page.size[el], _names(el), el.getparent(), el.text_content()
    inner = any(a in page.clean for a in el.iterancestors())  # of a part that was looked through and stays
    if not inner and looks_like_instruction(text):
        return False
    stays = _worth_a_click(page, el, alone, size, names, up) and (inner or not page.is_a_copy(el, text))
    if stays:
        page.clean.add(el)
        if el.tag == "pre":  # the writer of code leaves out what is hidden
            for key in ("hidden", "style"):
                el.attrib.pop(key, None)
    return stays


def _worth_a_click(page: _Page, el, alone: bool, size: int, names: str, up) -> bool:
    if (el.tag == "pre" or len(el) == 1 and el[0].tag == "pre") and any(a.get("role") == "tabpanel" or a in page.opened for a in el.iterancestors()):
        return True  # the commands for another system
    if el.tag in HEADINGS:
        return False  # the name of another plan, there to keep a space
    if _holds_a_table(el) or el.get("aria-hidden") == "true" and not _unseen(el) and (el.tag == "pre" or el.find(".//pre") is not None):
        return True
    if el in page.about:
        return True
    if (el.get("role") or "").lower() in _ROLES or not size or _POPUP.search(names) or _BESIDE.search(names) or _MENU.search(names):
        return False
    if size < 5000 and size < .3 * page.size.get(page.body, 0) and sum(page.size.get(code, 0) for code in el.iter("pre")) > .6 * size:
        return True  # the source of an example, behind a button that is only a picture; not the whole page once more
    item = next((a for a in islice(el.iterancestors(), 4) if a.tag in ("li", "article")), None)
    if item is not None and any(True for _ in el.iter(*HEADINGS)) and page.link_share(el) < .3:
        if item not in page.items:
            page.items[item] = bool(_open_words(item))
        if not page.items[item]:
            return True  # an item without any other words: a script puts them in their place
    before, after = (el.getprevious(), el.getnext()) if alone else (None, None)
    above = " ".join(before.text_content().split()) if before is not None and isinstance(before.tag, str) else ""
    below = " ".join(after.text_content().split()) if after is not None and isinstance(after.tag, str) else ""
    asked = len(above) < 200 and above.endswith(("?", "？", "...", "…"))
    if size < 200 and not asked and (_MESSAGE.search(el.get("class") or "") or _MESSAGE_ID.fullmatch(el.get("id") or "")):
        return False
    if (el.get("role") or "") == "region" or _PANEL.search(names) or _TABS.search(f"{up.tag} {_names(up)}"):
        return True
    if sum(page.size.get(k, 0) for k in el.iter("div", "section") if k in page.opened or k.get("role") == "region") > size / 2:
        return True  # a wrapper around what a button opens
    opener = asked
    if above and not opener:
        opener = before.tag in (*HEADINGS, "summary") or before.get("aria-expanded") or before.get("aria-controls") \
            or len(above) < 200 and _OPENER.search(_names(before)) \
            or len(above) < 60 and (_UNFOLD.match(above) or el.get("id") and el.get("id") in (before.get("onclick") or ""))
    if not opener and alone:
        opener = any(_a_button_opens(part) for part in (before, up.getprevious()))
    if below and not opener and size > 30 and len(below) < 40:
        opener = _UNFOLD.match(below) or after.tag == "button" and not _CONTROL.fullmatch(below)
    return bool(opener) and (asked or page.link_share(el) < .5 or bool(_UNFOLD.match(above) or _UNFOLD.match(below)))


def _a_button_opens(part) -> bool:
    """A line with a button to unfold what comes below: the name of a field, whose parts follow."""
    return part is not None and part.tag in ("div", "p", "span", *HEADINGS) and len(part.text_content()) < 300 \
        and sum(b.get("aria-expanded") == "false" for b in part.iter("button")) == 1


def _open_words(whole) -> str:
    shut: set = set()
    words = []
    for el in whole.iter():
        if el is not whole and (el.getparent() in shut or el.tag in ("textarea", "select", "button", "dialog", "aside", "nav", "footer")
                                or el.get("class") and _BESIDE.search(el.get("class"))
                                or _covered(el) and (_unseen(el) or el.tag not in _INLINE)):
            shut.add(el)
        else:
            words.append(el.text or "")
        if el is not whole and el.getparent() not in shut:
            words.append(el.tail or "")
    return "".join("".join(words).split())


def _unseen(el) -> bool:
    return el.get("hidden") is not None or bool(_CSS_HIDDEN.search(el.get("style") or ""))


_ABOUT = re.compile(r"\W*(?:(?:close|schließen|fermer|cerrar|chiudi|sluiten)\b\W*)?(?:(?:product|technical|more|full|key|all) )?(?:information|details|specifications?|specs|materials?|features|description|"
                    r"what.s (?:included|in the box)|(?:results )?includes?|how (?:it|your|this|we|does|to (?!find us|contact))|ingredients|composition|care\b|fit (?:guide|&|and)|siz(?:e|ing) (?:guide|chart)|dimensions|"
                    r"measurements|warranty|(?:shipping|delivery) (?:&|and|information|options|times|costs)|returns?(?: policy| &| and)|produkt(?:details|information)|größen\w*|material|versand(?! nach)|lieferung|"
                    r"caractéristiques|composition|livraison|guide des tailles|detalles|características|envío|guía de tallas|dettagli|materiali|spedizione)", re.I)


_YOURS = re.compile(r"cookie|\b(?:(?:your|my|shopping) (?:\w+ )?(?:cart|basket|bag)|(?:cart|basket|bag) is empty|(?<!to )(?<!in )(?:your|my|an|create) account|warenkorb|(?:mein|dein|ihr) konto|"
                    r"(?:mon|votre) (?:panier|compte)|(?:mi|tu) (?:carrito|cuenta)|carrello)\b", re.I)


def _about_the_thing(page: _Page, el) -> bool:
    """A box that opens over a page and tells more about what the page is about: "What's included", "Materials and care"."""
    if not 60 < page.size.get(el, 0) < 8000 or page.link_share(el) > .3 or not _ABOUT.match(words := " ".join(" ".join(islice(el.itertext(), 40)).split())) \
            or _YOURS.search(words[:200]) or re.search(r"accept all(?! \w)|accept all cookies", el.text_content(), re.I):
        return False
    return not any((f.get("type") or "text").lower() in _FIELDS for f in el.iter("input")) and _CONSENT.search(_names(el)) is None


def _holds_a_table(el) -> bool:
    """Sizes or measures in a box that a button opens. A table of cookies is not one."""
    for table in [*el.iter("table"), *([el] if el.find(".//div[@role='row']") is not None else [])]:
        rows = [row for row in table.iter("tr", "div") if (row.tag == "tr" or row.get("role") == "row") and len(row) > 1 and _letters(row.text_content())]
        days = [int(text) for row in rows if len(row) == 7 for cell in row for text in [cell.text_content().strip()] if re.fullmatch(r"[0-9]{1,2}", text)]
        steps = list(zip(days, days[1:]))  # in a month the numbers run on from one week to the next
        if len(days) > 14 and max(days) < 32 and sum(b - a == 1 for a, b in steps) > .6 * len(days) and all(b > a or b < 3 for a, b in steps):
            continue  # a calendar to pick a date from
        if len(rows) > 2:
            return not re.search(r"cookie|consent|trackers|subtotal", el.text_content(), re.I) \
                and not any((f.get("type") or "text").lower() in _FIELDS for f in table.iter("input"))
    return False


def _one_of_a_row(el) -> bool:
    """A slide or a tab: it is hidden while another one like it is shown. A copy of a shown one is not needed."""
    if not _covered(el) or el.getparent() is None or el.tag not in ("li", "tr", "a", "div", "section", "article") \
            and not (el.tag == "button" and _MONEY.search(el.text_content())):
        return False
    name = (el.get("class") or "").split()[:1]
    others = [k for k in el.getparent() if k.tag == el.tag and k is not el and (k.get("class") or "").split()[:1] == name]
    if not name and el.tag not in ("li", "tr") and next(el.iter("pre"), None) is None or len(others) > 200:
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


def _drop_what_is_told(el, told: set) -> None:
    """Leave of a copy only the sentences that the other one has not."""
    if not any(len(text) > 15 and text not in told for text in map(_plain, el.itertext())):
        _remove(el)
    elif el.tag in ("div", "section", "ul", "ol", "nav") and not _letters(el.text):
        for child in list(el):
            if isinstance(child.tag, str):
                _drop_what_is_told(child, told)


def _announced(el) -> bool:
    """A list with a sentence above it that leads to it: "All parts of this series:"."""
    before = el.getprevious()
    return before is not None and before.tag == "p" and len(before.text_content()) > 25 and before.text_content().strip().endswith((":", "："))


def _between_paragraphs(el) -> bool:
    """A box that stands in the running text."""
    near = [k for step in (el.itersiblings(preceding=True), el.itersiblings()) for k, _ in zip(step, range(3))]
    return sum(k.tag == "p" for k in near) > 1


_PARTS = frozenset("div section ul ol form p table dl details center fieldset li article header".split())


def _by_name(page: _Page):
    """Reasons from the names that the site's own code gives to a part."""
    boxes = [el.get("class") for el in page.body.iter("div", "section") if _POPUP.search(el.get("class") or "")][:500]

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
        found = _POSTER.search(names)
        if found and page.size[el] < 1500 and ("sig" not in found[0] or any(_POST.search(_names(up)) for up in el.iterancestors())):
            return "about the poster"
        if _OVERLAY.search(names):
            return "pop-up"
        found = _BESIDE.search(names)
        if found and next(el.iter("pre"), None) is not None:
            return None  # an example that can be shared or copied
        if found and "pag" in found[0].lower() and (page.size[el] > 400 or any(True for _ in el.iter("h2", "h3", "h4"))):
            return None
        up = el.getparent()
        if found and _POPUP.search(found[0]) and (up.get("role") == "tabpanel" or up in page.opened or _holds_a_table(el) or el in page.about):
            return None  # what a tab shows, on a phone in a box of its own
        if found and _POPUP.search(found[0]) and "cart" not in names.lower() and page.link_share(el) < .3 \
                and len(_MONEY.findall(el.text_content()[:2000])) > 2:
            return None  # the prices for larger amounts
        if found and "announce" in found[0].lower() and not re.search(r"slid|swiper|ticker|marquee|bar\b", names, re.I) and any(
                True for part in (el, up) if part is not page.body for _ in part.iter("h1", "h2", "h3", "h4")):
            return None  # the news of a course; a line across the page has no title
        if found and page.front and (re.search(r"related|recommend|popular|sell", found[0], re.I) or "advert" in found[0].lower() and page.size[el] > 200):
            return None  # the front page of a site has nothing that it could be related to
        if found and re.match(r"[-_\s]*(?:advert|ads?\b|ad[-_])", found[0], re.I) and page.size[el] > 1000 and (
                page.link_share(el) < .3 or sum(1 for _ in el.iter("h1", "h2", "h3", "h4")) > 5 or page.size[el] > page.size[page.body] / 2):
            return None  # an essay, or the whole page, in a box with that name
        if found and "recommend" in found[0].lower() and page.size[el] < 6000 and (
                _is_a_plan(page, el) or _no_things(el) and len(re.findall(r"[^\W\d_]{3,}", el.text_content())) > 3):
            return None
        if found and _POPUP.search(found[0]) and boxes.count(el.get("class")) > 2 and _between_paragraphs(el):
            return None  # the exercises of a lesson
        if found and not (_POPUP.search(found[0]) and _OPENED.search(names)):
            return f"named {found[0].strip(' -_')!r}"
        return None

    return judge


def _controls(page: _Page):
    """Words to press, such as "Share" or "Add to cart", that stand alone."""
    stays = {"td", "th", "dt", "dd", "code", "pre", "strong", "em", "kbd", *HEADINGS}
    in_text: dict = {}  # parent -> other words stand right in it
    lists: dict = {}

    def pressed(el, word: str) -> bool:
        """It is a button, or a link that does something."""
        for part in [el, *el.iter("a", "button"), *_up_to_block(el)]:
            if part.tag in ("button", "label", "summary") or (part.get("role") or "") in ("button", "menuitem", "tab", "option") or part.get("onclick"):
                return True
            if _PRESSED.search(_names(part)):
                return True
            if part.tag == "a":
                href = (part.get("href") or "#").strip().lower()
                if href in ("#", "#!") or href.startswith("javascript:") or "?" in href:
                    return True
                return word not in href.rpartition("#")[2] if "#" in href else not href.rstrip("/").endswith(word)
        return False

    def one_of_a_list(el) -> bool:
        """"open" among the names of other functions"""
        item = next((up for up in [el, *el.iterancestors()] if up.tag == "li"), None)
        if item is None or item.getparent() is None:
            return False
        up = item.getparent()
        if up not in lists:
            words = [k.text_content().strip() for k in list(up)[:60] if isinstance(k.tag, str)]
            words = [w for w in words if w]
            lists[up] = sum(not _CONTROL.fullmatch(w) for w in words) > len(words) / 2
        return lists[up]

    def judge(el) -> str | None:
        if el.tag in stays or not 0 < page.size[el] < 24:
            return None
        word = el.text_content().strip()
        if not _CONTROL.fullmatch(word) or word.endswith("()"):
            return None
        up = el.getparent()
        if up not in in_text:
            in_text[up] = bool(_letters(up.text)) or any(_letters(child.tail) for child in up)
        if in_text[up] or any(part.tag in stays for part in _up_to_block(el, 6)):
            return None  # a word in a sentence, a name in a table
        if _ALSO_NAMES.fullmatch(word) and (one_of_a_list(el) or not pressed(el, word.lower().strip())):
            return None
        return "a control"

    return judge


def _up_to_block(el, steps: int = 4) -> list:
    """The parts around a word, up to the paragraph, the cell or the box it stands in."""
    out = []
    for up in el.iterancestors():
        out.append(up)
        if up.tag in _BLOCKY or len(out) == steps:
            break
    return out


def _tells(el) -> bool:
    """Links that say something: "Genre: Action, Adventure", or a price."""
    labels = [b for b in el.iter("b", "strong", "dt", "th", "span", "div") if len(b) == 0 and (b.text or "").strip().endswith(":")]
    return len(labels) > 1 or bool(_MONEY.search(el.text_content()))


def _has_a_title(el, seen: dict) -> bool:
    """A list of things with pictures under a small title of its own: "Best books of the year" on the front page of a shop."""
    small = ("h2", "h3", "h4")

    def titled(part):
        return any(True for _ in part.iter(*small)) or any(True for _ in part.itersiblings(*small, preceding=True))

    up = el.getparent()
    if up not in seen:  # three pictures, a title
        seen[up] = len(list(islice(up.iter("img"), 3))) == 3, titled(up)
    pictures, title = seen[up]
    return pictures and (title or titled(el))


def _menus(page: _Page):
    """Lists of short links: named as a menu, or standing before the title of the page."""
    links: dict = {}
    own = set()  # parts with a link to this very page, as the menu of a site has
    for el in reversed(page.order):
        links[el] = 1 if el.tag == "a" else sum(links.get(child, 0) for child in el)
        if el in own or el.tag == "a" and "#" not in (el.get("href") or "#") and page.url \
                and _joined(page.url, el.get("href")) == page.url:
            own.update((el, el.getparent()))
    main = {el for box in page.body.xpath(".//main | .//*[@role='main']") for el in box.iter()}
    seen: dict = {}
    alike: dict = {}  # class -> letters in all parts of that class
    for el in page.order:
        if el.get("class") and el.tag in _PARTS and links.get(el, 0) > 2:
            alike[el.get("class")] = alike.get(el.get("class"), 0) + page.size[el]

    def judge(el) -> str | None:
        if 0 < links[el] < 4 and el.tag in _PARTS and page.size[el] < 200 and page.link_share(el) > .95 \
                and _TURN.match(el.text_content()):
            return "links to the pages before and after"
        if el.tag not in _PARTS or el.tag == "article" or links[el] < 3 or page.link_share(el) < .6:
            return None
        if el in own and links[el] > 7 and page.link_share(el) > .9 and page.linked[el] / links[el] <= MENU_WORDS \
                and not _announced(el):
            return OWN_MENU
        if page.linked[el] / links[el] > MENU_WORDS:
            return None
        found = _MENU.search(_names(el))
        if found and found[0].strip(" -_").lower() in ("links", "categories") and el not in page.before \
                and alike.get(el.get("class"), 0) > .35 * page.size[page.body]:
            return None  # an index: one list for every letter
        if found and page.front and sum(1 for h in el.iter("h2", "h3", "h4") if h.find(".//a") is not None or h.getparent().tag == "a") > 2:
            return None  # the picks of the editors
        if found and not _tells(el):
            return f"named {found[0].strip(' -_')!r}, only links"
        if el in page.before and links[el] > 3 and not (el in main and _has_a_title(el, seen)) \
                and len(_PRICE.findall(el.text_content()[:2000])) * 8 < min(links[el], 100):
            return BEFORE_TITLE
        return None

    return judge


def _no_things(el) -> bool:
    """The recommendations of a report, a card with a badge: other things to read have a link each."""
    links = list(el.iter("a"))
    return len({(a.get("href") or "").split("?")[0].split("#")[0] for a in links} - {""}) < 3 \
        and len({" ".join(a.text_content().split()) for a in links} - {""}) < 3


def _is_a_plan(page: _Page, el) -> bool:
    """A plan of a price list: "$16 per seat a month". Other products under a page have no such price."""
    return page.link_share(el) < .4 and bool(_PER_MONTH.search(el.text_content()[:20_000]))


def _by_title(page: _Page, story: bool = False):
    """Parts under a title of their own such as "Related products"."""

    def cards(el) -> bool:
        """Several things, each with a link of its own: articles with their first sentences."""
        links = [a for a in el.iter("a") if page.size.get(a, 0) > 7 and not _letters(a.getparent().text) and not _letters(a.tail)]
        count = max(len(links), sum(1 for _ in el.iter("h3", "h4", "h5")) - 1, len(_MONEY.findall(el.text_content())))
        return count > 2 and page.prose[el] < 200 * count

    lists = not story and _lists_pages(page.body)

    def elsewhere(el) -> bool:
        """Books, projects and sites that the author recommends, not more pages of this site."""
        hosts = [_host(a.get("href")) for a in el.iter("a") if a.get("href")]
        own = _host(page.url)
        return sum(bool(h) and h != own for h in hosts) > .7 * len(hosts)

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
        text = " ".join(title.text_content().split())
        if lists and _NEWEST.fullmatch(text) or page.front and not re.search(r"\byou\b|viewed", text, re.I) and not _ASKS.fullmatch(text) or _BADGE.fullmatch(text) and page.size[el] < 6000 and (_is_a_plan(page, el) or _no_things(el)):
            return None
        if title.tag not in HEADINGS and len(text.split()) < 2:
            return None  # "Recommended" on a price card
        sentences = page.prose[el] > .4 * (page.size[el] - page.size[title])
        if _MORE.fullmatch(text):
            found = not sentences or cards(el) or page.size[el] < 3000 and "author" in text.lower()
        elif _ASKS.fullmatch(text):
            found = page.size[el] < 800 and (not sentences or next(el.iter("a", "form", "button", "input"), None) is not None)
        else:
            found = bool(_MORE_LIKELY.match(text)) and not sentences
        if found and not _ADVERTS.match(text) and not _ASKS.fullmatch(text) and elsewhere(el):
            return None
        return f"titled {text[:40]!r}" if found else None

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
    if page.prose[page.body] - sum(page.prose[el] for el in said) < 500:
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


def _more_of_the_front(page: _Page, region) -> list:
    """The parts of a front page that stand beside its <main>: dates of a tour, columns. The lists at the foot have short links."""
    found = []
    for el in [region, *region.iterancestors()]:
        if el is page.body:
            break
        for part in [*el.itersiblings("div", "section", preceding=True), *el.itersiblings("div", "section")]:
            links = sum(1 for _ in part.iter("a")) or 1
            titles = sum(1 for h in part.iter("h2", "h3", "h4") if page.size.get(h))
            if page.link_share(part) > .3 and any((a.get("href") or "").startswith(("tel:", "mailto:")) for a in part.iter("a")):
                continue  # the foot of the page: how to reach us
            if page.size.get(part, 0) > 200 and titles > 3 and (page.link_share(part) < .6 or part not in page.before and (
                    page.linked[part] / links > MENU_WORDS or titles > .4 * links)):
                found.append(part)
    return found


def _region(page: _Page):
    """The one element that a page marks as its content."""
    total = page.size[page.body] or 1
    said = page.size[page.body] - page.linked[page.body] or 1
    for path in (".//main", ".//*[@role='main']", ".//article"):
        found = page.body.xpath(path)
        found = [el for el in found if not any(a in found for a in el.iterancestors())]
        el = found[0] if len(found) == 1 else None
        share = max((page.size[el] - page.linked[el]) / said, page.size[el] / total) if el is not None else 0
        if share > REGION and not _more_outside(page, found[0]) and (page.heading is None or found[0] in page.above
                                                                        or share > .8):
            return found[0]
    return page.body


def _tells_a_story(body) -> bool:
    """It has paragraphs that follow each other. The lines under the titles of other pages stand alone."""
    long: dict = {}  # what the paragraphs stand in -> letters
    for p in body.iter("p"):
        text = len(p.text_content().strip())
        if text > 150 and sum(len(a.text_content()) for a in p.iter("a")) < .5 * text and not any(a.tag == "li" for a in p.iterancestors()):
            long[p.getparent()] = long.get(p.getparent(), 0) + text
    return max(long.values(), default=0) > 1000


def _lists_pages(region) -> bool:
    titles = [h for h in region.iter(*HEADINGS[1:]) if h.text_content().strip()]
    linked = sum(1 for h in titles if any(not (a.get("href") or "#").startswith("#") for a in h.iter("a"))
                 or any(up.tag == "a" for up in h.iterancestors()))
    return linked >= 5 and linked > .6 * len(titles)


def read_all(doc, url: str | None = None, menus: bool = True) -> str:
    """Everything on a parsed page as Markdown. menus=False leaves menus, footers and forms out. Changes the document."""
    base = doc.find(".//base[@href]")
    base = base.get("href") if base is not None else None
    page = _Page(doc, url or "", ())
    if not menus:
        for el in list(page.body.iter("nav", "footer", "aside", "form")):
            _remove(el)
    code_tables(page.body)
    square_tables(page.body)
    return Writer(url, base).write(page.body)


def read(doc, url: str | None = None, hidden: bool = False, keep: tuple[str, ...] = (), story: bool = False) -> Reading:
    """The content of a parsed page as Markdown. Changes the document.

    hidden=True keeps the parts that the page itself does not show. keep=("footer",) keeps the
    parts that would be left out with that word in the reason or in the tag, see Reading.dropped."""
    base = doc.find(".//base[@href]")
    base = base.get("href") if base is not None else None
    page = _Page(doc, url or "", keep)
    told: set = set()
    for el in page.order:  # with all that is in them
        if el not in page.about and (el.tag == "dialog" or el.get("role") == "dialog" or _POPUP.search(f"{el.tag} {_names(el)}")) and _about_the_thing(page, el):
            words = "".join(el.text_content().split())
            if words not in told:  # once: phones have a copy
                page.about.update(el.iter())
            if not any(up.tag in ("header", "aside", "nav", "footer") or _covered(up) for up in el.iterancestors()):
                told.add(words)
    for judge in (_by_kind(page, hidden), _by_name(page), _by_title(page, story)):
        page.sweep(judge)
    if story:
        page.sweep(_after_the_story(page), share=1)
    region = page.body if any(word in "outside the main part" for word in page.keep) else _region(page)
    parts = [region, *(_more_of_the_front(page, region) if page.front and region is not page.body else [])]
    for part in parts:
        page.sweep(_menus(page), part, share=.35)
        page.sweep(_controls(page), part, share=.05)
    page.kept_parts += parts[1:]
    if region is not page.body:
        rest = page.size[page.body] - sum(page.size[part] for part in parts)
        if rest:
            page.dropped.append(Dropped("outside the main part", f"not in <{region.tag}>", rest, ""))
    inside = set(region.iter())
    beside = [el for el in page.kept_parts if el not in inside]
    for part in (region, *beside):
        code_tables(part)
        square_tables(part)
    text = Writer(url, base).write(region)
    if region is not page.body and page.heading is not None and page.heading not in set(region.iter()):
        text = f"# {' '.join(page.heading.text_content().split())}\n\n{text}"
    text = "\n\n".join(filter(None, [text, *(Writer(url, base).write(el) for el in beside)]))
    return Reading(text, page.dropped, page.manual, _lists_pages(region), region is not page.body and page.heading is not None,
                   len(page.kept_parts))
