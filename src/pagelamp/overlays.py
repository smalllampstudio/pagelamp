"""Leave out what stands over a rendered page: sign-up boxes, cookie notices, chat windows."""
import re

import lxml.html

_LOOK = "data-pagelamp-v"  # how the browser shows an element, see hidden.VISIBILITY_JS
_LEAST_LEFT = 200  # letters; a page that would have less without the box is shown with it
_FAR_OUT = re.compile(r"(?:^|;)(?:left|top):-\d{4,}(?:\.\d+)?px")


def _letters(el) -> int:
    return sum(len("".join(text.split())) for text in el.xpath(".//text()[not(ancestor::script or ancestor::style or ancestor::noscript)]"))


def _dialog(el) -> bool:
    return el.tag == "dialog" or "dialog" in (el.get("role") or "") or el.get("aria-modal") == "true"


def drop_overlays(html: str) -> str:
    """The page without the boxes that are fixed to the window, and without labels placed far outside of it.
    Some apps lay the whole page out in a fixed box; that one is the page."""
    doc = lxml.html.document_fromstring(html)
    total = _letters(doc)
    boxes = doc.xpath(f"//*[contains(@{_LOOK}, 'position:fixed')]")
    inside = {el for box in boxes for el in box.iter()}
    titled = any(el not in inside for el in doc.iter("main", "h1", "article"))  # the page itself is not in a box
    for el in boxes:
        size = _letters(el)
        if any(True for _ in el.iter("main", "h1", "article")) and not _dialog(el):
            continue
        if total - size > _LEAST_LEFT if _dialog(el) else titled or size < total / 2:
            _take_out(el)
            total -= size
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
