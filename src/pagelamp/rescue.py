"""Find the main text that Crawl4AI's overlay cleanup took out of a browser page.

The cleanup removes positioned elements. On some sites the whole article sits in one,
and on others the removal makes the page's own script replace it with an error page.
"""
import re

import lxml.html

_MAIN = "//main|//*[@role='main']"
_SKIP = {"script", "style", "noscript", "template"}
_MIN_LOST = 500  # characters of visible main text worth restoring


def _regions(doc):
    """The outermost main elements, or the outermost articles of a page without one."""
    for path in (_MAIN, "//article"):
        found = doc.xpath(path)
        if found:
            nested = set(found)
            return [el for el in found if not any(a in nested for a in el.iterancestors())]
    return []


def _dialog(el):
    return el.tag == "dialog" or "dialog" in el.get("role", "") or el.get("aria-modal") == "true"


def _aside(el):
    """A dialog, toolbar or side menu inside the main region, not the text itself."""
    if el.tag in {"nav", "aside", "dialog"}:
        return True
    style = el.get("data-pagelamp-v", "")
    return ((_dialog(el) or "position:fixed" in style or "position:sticky" in style)
            and not el.xpath(".//main|.//article|.//h1"))


def _length(regions, visible=False):
    total, pending = 0, list(regions)
    while pending:
        el = pending.pop()
        total += len(" ".join((el.text or "").split()))
        for child in el:
            total += len(" ".join((child.tail or "").split()))
            if not isinstance(child.tag, str) or child.tag in _SKIP:
                continue
            if visible and (_aside(child) or _hidden(child)):
                continue
            pending.append(child)
    return total


def _hidden(el):
    style = el.get("data-pagelamp-v", "")
    return "display:none" in style or "visibility:hidden" in style


def _titles(doc):
    return {_plain(h.text_content()) for h in doc.iter("h1")
            if not any(_hidden(el) for el in (h, *h.iterancestors()))} - {""}


def lost_main(before: str, after: str) -> str | None:
    """The page reduced to its main region, when cleanup removed it; else None.

    before is the measured page (hidden.VISIBILITY_JS), after is what cleanup left. The
    region has to hold the page's title (h1), no title may be left after cleanup, and most
    of the region's text has to be gone too. Otherwise the text is still there, and what
    went was a menu, a notice or a dialog.
    """
    doc = lxml.html.document_fromstring(before)
    regions = [el for el in _regions(doc) if not any(_hidden(a) or _dialog(a) for a in (el, *el.iterancestors()))]
    size = _length(regions, visible=True)
    if size < _MIN_LOST or not any(_titles(el) for el in regions):
        return None
    if after.strip():
        left = lxml.html.document_fromstring(after)
        if _titles(doc) & _titles(left) or _length(_regions(left)) * 3 > size:
            return None
    # Ancestors stay, since colours and visibility are measured relative to them.
    path = {a for el in regions for a in el.iterancestors()}
    for parent in path - {doc}:
        parent.text = None
        for child in list(parent):
            if child in path or child in regions:
                child.tail = None
            else:
                parent.remove(child)
    for region in regions:
        for el in list(region.iterdescendants()):
            if isinstance(el.tag, str) and el.tag not in {"nav", "aside"} and _aside(el):
                el.drop_tree()
    return lxml.html.tostring(doc, encoding="unicode")


_NUMBER = re.compile(r"^\s*\d+[.)]\s+")  # list numbers are not in the page's text
_TARGET = re.compile(r"\]\([^)]*\)")


def _plain(text: str) -> str:
    text = _TARGET.sub("", _NUMBER.sub("", text))
    return "".join(c for c in text.casefold() if c.isalnum())


def missing_blocks(short: str, full: str, before: str, skip: list[str]) -> str:
    """Blocks of the first result that the restored text lacks, such as a price beside the
    main region. Text that was not on the page before cleanup (an error message) stays out,
    and so do the skip passages, which were reported as removed."""
    doc = lxml.html.document_fromstring(before)
    for el in doc.xpath("//script|//style|//noscript|//template"):
        el.drop_tree()  # an app's error text is often in its scripts
    page, everything = _plain(doc.text_content()), _plain(full)
    lines = {_plain(line) for line in full.splitlines()}
    skip = [key for text in skip if (key := _plain(text))]
    kept = []
    blocks = []
    for block in re.split(r"\n\s*\n", short):
        if blocks and blocks[-1].count("```") % 2:
            blocks[-1] += "\n\n" + block  # a blank line inside a code block
        else:
            blocks.append(block)
    for block in blocks:
        if skip:
            block = "\n".join(line for line in block.splitlines() if not (key := _plain(line)) or not any(
                text in key or len(key) > 12 and key in text for text in skip))
        keys = [key for line in block.splitlines() if (key := _plain(line))]
        if (keys and all(key in page for key in keys)
                and any(key not in lines and (len(key) < 40 or key not in everything) for key in keys)):
            kept.append(block.strip("\n"))
    return "\n\n".join(kept)
