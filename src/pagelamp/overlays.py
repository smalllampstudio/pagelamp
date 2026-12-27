"""Leave out what stands over a rendered page: sign-up boxes, cookie notices, chat windows."""
import re

import lxml.html

_LOOK = "data-pagelamp-v"  # how the browser shows an element, see hidden.VISIBILITY_JS
_LEAST_LEFT = 200  # letters; a page that would have less without the box is shown with it
_FAR_OUT = re.compile(r"(?:^|;)(?:left|top):-\d{4,}(?:\.\d+)?px")
_ASKS = re.compile(r"\b(?:cookies?|consent|privacy (?:policy|settings)|personal data|newsletter|sign up|subscribe)\b|datenschutz|einwilligung|"
                   r"confidentialité|consentement|consentimiento|privacidad|informativa|consenso|同意|クッキー|隐私|隱私", re.I)
_NAMED = re.compile(r"cookie|consent|gdpr|ccpa|\bcmp\b|onetrust|didomi|newsletter|pop-?up|toast|snackbar", re.I)
_AGREE = re.compile(r"accept|agree|allow|reject|decline|akzeptieren|zustimmen|ablehnen|accepter|refuser|aceptar|rechazar|accett|rifiut|同意|接受|拒否|拒绝", re.I)


def _letters(el, links: bool = True) -> int:
    skip = "ancestor::script or ancestor::style or ancestor::noscript" + ("" if links else " or ancestor::a or ancestor::nav or ancestor::button")
    return sum(len("".join(text.split())) for text in el.xpath(f".//text()[not({skip})]"))


def _dialog(el) -> bool:
    return el.tag == "dialog" or "dialog" in (el.get("role") or "") or el.get("aria-modal") == "true"


def _wants_something(el) -> bool:
    """A box that asks for consent or an address, by its name or by its words."""
    names = f"{el.get('id') or ''} {el.get('class') or ''} {el.get('aria-label') or ''}"
    if _NAMED.search(names):
        return True
    if len(_ASKS.findall(el.text_content())) < 2:
        return False
    if any("mail" in f"{field.get('type')} {field.get('name')} {field.get('placeholder')}".lower() for field in el.iter("input")):
        return _letters(el) < 600
    return any(_AGREE.search(button.text_content()) for button in el.iter("button", "a"))


def drop_overlays(html: str) -> str:
    """The page without the boxes that are fixed to the window, and without labels placed far outside of it.

    Some apps lay the whole page out in fixed boxes; those are the page. So a box goes only when the page
    under it has more to say than the box, or when the box asks for something."""
    doc = lxml.html.document_fromstring(html)
    fixed = doc.xpath(f"//*[contains(@{_LOOK}, 'position:fixed')]")
    boxes = [el for el in fixed if not any("position:fixed" in (up.get(_LOOK) or "") for up in el.iterancestors())]
    size = {el: _letters(el) for el in boxes}
    beneath = _letters(doc) - sum(size.values())
    told = _letters(doc, links=False) - sum(_letters(el, links=False) for el in boxes)  # without menus
    for el in boxes:
        holds_the_page = any(True for _ in el.iter("main", "h1", "article"))
        asks = told > 0 and _wants_something(el)
        if holds_the_page and size[el] > told or not _dialog(el) and holds_the_page and not asks:
            goes = False  # what was opened over a list, with the address of its own
        else:
            goes = asks or size[el] < told or _dialog(el) and beneath > _LEAST_LEFT
        if goes:
            _take_out(el)
    for el in doc.xpath(f"//*[contains(@{_LOOK}, 'position:absolute')]"):
        if _FAR_OUT.search(el.get(_LOOK)) and _letters(el) < 300:
            _take_out(el)
    return lxml.html.tostring(doc, encoding="unicode")


def _take_out(el) -> None:
    if el.getparent() is not None:
        el.drop_tree()


def forget_looks(html: str) -> str:
    doc = lxml.html.document_fromstring(html)
    for el in doc.xpath(f"//*[@{_LOOK}] | //*[@data-pagelamp-measured]"):
        for key in (_LOOK, "data-pagelamp-measured"):
            el.attrib.pop(key, None)
    return lxml.html.tostring(doc, encoding="unicode")
