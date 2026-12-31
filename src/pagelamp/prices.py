"""Prices the way the page shows them.

Shops build a price from pieces: "$" + "29" + a small "99", or the new price right beside the old one. The style sheet
keeps the pieces apart on the screen; as plain text they read "$2999" and "$98.00$130.00". mend() puts the point and the
spaces in. offer() reads the price a shop publishes for search engines, for pages whose text does not say it."""
from __future__ import annotations

import functools
import json
import re
from collections.abc import Callable

_SIGN = r"[$€£¥₹₽₩]"
_SPLIT = re.compile(rf"{_SIGN}|\d\s*(?:kr|zł|Kč|Ft|lei)\b")
_CENTS = re.compile(r"\s*([.,]?)(\d\d)\s*")
_BEFORE = re.compile(rf"({_SIGN}\s*)?(?<![\d.,])(\d{{1,3}}(?:[.,' \xa0]\d{{3}})+|\d{{1,6}})([.,]?)\s*$")
_AFTER = re.compile(rf"\s*(?:{_SIGN}(?!\s?\d)|kr\b|zł|Kč|Ft\b|lei\b)")
# The name of a piece that holds the cents: "price__cents", "priceFraction", not "accent" or "text-center"
_SMALL = re.compile(r"(?:(?<![A-Za-z])[Cc]|(?<=[a-z])C)ents?(?![a-z])|(?:(?<![A-Za-z])|(?<=[a-z])(?=[A-Z]))(?:[Dd]ecimals?|[Ff]raction|[Mm]inor)(?![a-z])")
_HIGH = re.compile(r"(?:(?<![A-Za-z])|(?<=[a-z])(?=[A-Z]))(?:[Ss]uper(?:[Ss]cript)?|[Ss]up)(?![a-z])")  # says that it is raised: cents or a footnote
_UNIT = re.compile(r"(?<![^\W\d_])(?:[mckd]?m|ft|in|yd|qm|sq)\s*$", re.I)  # m²
_NOTE = re.compile(r"note|ref\b|cite|citation", re.I)
_USUAL = {49, 79, 89, 90, 95, 97, 98, 99}  # cents that shops like; few texts have as many footnotes
_NO_NAME = re.compile(r"(?<!\S)(?:[a-z]{1,2}\d+|\w+_\d+|\w*(?:TextRun|textrun|Error|Issue)\w*|[SB]CX\w*)(?!\S)")
_ONLY_PRICE = re.compile(rf"(?:{_SIGN}|[\d.,'\s\xa0*-]|kr|zł|Kč|Ft|lei|EUR|USD|GBP|US|CA|AU)+")
_PER = re.compile(r"\s*(?:$|[^\w\s%]|(?:per|each|a|an|pro|par|al|je|por|was|now|incl|excl|inkl|exkl|zzgl|statt|USD|EUR|GBP|CAD|AUD)\b)", re.I)
_TYPED = ("pre", "code", "kbd", "samp", "tt", "textarea", "script", "style")
_RAISED = re.compile(r"vertical-align\s*:\s*(?!baseline|middle|bottom|inherit)|font-size\s*:\s*(?:[1-9]px|1[0-3]px|0?\.[1-8]\d*r?em|[1-8]\d%)", re.I)
_PIECES = ("span", "sup", "small", "b", "strong", "em", "i", "bdi", "div", "font")
_OLD = ("s", "del", "strike")
_PRICE_END = re.compile(rf"{_SIGN}\s?\d[\d.,]*$|\d\s?{_SIGN}$")
_PRICE_START = re.compile(rf"{_SIGN}\s?\d|\d[\d.,]*\s?{_SIGN}")
_BLOCKS = frozenset("p div li ul ol dl dt dd table tr td th section article h1 h2 h3 h4 h5 h6 body main form header footer aside".split())


def mend(html: str) -> str:
    """The page with its prices in one piece; the same string when there is nothing to mend."""
    if not _SPLIT.search(html):
        return html
    import lxml.html

    try:
        doc = lxml.html.fromstring(html)
        changed = _join_cents(doc) + _part(doc)
    except Exception:
        return html
    if not changed:
        return html
    for el in doc.iter("a", "img", "area", "source"):  # white space around an address would become a part of it
        for name in ("href", "src"):
            if (address := el.get(name)) and (clean := re.sub(r"[\r\n\t]", "", address.strip())) != address:
                el.set(name, clean)
    return lxml.html.tostring(doc, encoding="unicode")


def _begins(el, enough: int = 40) -> str:
    """The first characters of an element's text."""
    out = ""
    for text in el.itertext():
        out += text
        if len(out) > enough:
            break
    return out


def _ends(el) -> str:
    """The last characters of an element's text; of a large one those of its last piece."""
    if sum(1 for _ in zip(el.iter(), range(30))) < 30:
        return "".join(text[-40:] for text in el.itertext())[-40:]
    while len(el) and isinstance(el[-1].tag, str) and not el[-1].tail:
        el = el[-1]
    return ((el[-1].tail if len(el) else el.text) or "")[-40:]


def _text_before(el, boxes: bool = False, up: int = 2):
    """Where the text right before an element is: (node, "text" or "tail"). It is in the same line,
    or with `boxes` in a <div> beside it."""
    apart = _BLOCKS - {"div"} if boxes else _BLOCKS
    if el.tag in apart:
        return None
    while up >= 0:
        at = el.getprevious()
        while at is not None:
            if (at.tail or "").strip():
                return at, "tail"
            if isinstance(at.tag, str):
                if at.tag in ("script", "style", "br") or at.tag in apart or at.tag in _OLD:
                    return None
                last = at
                while len(last) and isinstance(last[-1].tag, str) and not (last[-1].tail or "").strip():
                    last = last[-1]
                    if last.tag in apart or last.tag in _OLD:
                        return None
                if len(last):
                    return last[-1], "tail"
                if (last.text or "").strip():
                    return last, "text"
            at = at.getprevious()
        parent = el.getparent()
        if parent is None or parent.tag in ("body", "html"):
            return None
        if (parent.text or "").strip():
            return parent, "text"
        if parent.tag in apart or parent.tag in _OLD:
            return None
        el, up = parent, up - 1
    return None


def _text_after(el) -> str:
    if (el.tail or "").strip():
        return el.tail
    nxt = el.getnext()
    return _begins(nxt) if nxt is not None and isinstance(nxt.tag, str) and nxt.tag not in ("script", "style") else ""


def _is_typed(el) -> bool:
    return any(up.tag in _TYPED for up in (el, *el.iterancestors()))


def _is_high(el) -> bool:
    return el.tag == "sup" or bool(_HIGH.search(el.get("class") or ""))


def _has_footnotes(doc) -> bool:
    """A page that counts its notes has a raised number that is not behind a unit (m²) or an amount."""
    for el in doc.iter("sup", "span", "a", "small"):
        if _is_high(el) and re.fullmatch(r"\W*\d{1,3}\W*", _begins(el, 9)) and (where := _text_before(el)):
            before = getattr(*where)[-20:]
            alone = re.fullmatch(r"\W*[1-9]\W*", _begins(el, 9))  # one digit is never cents
            if (alone or re.search(r"[^\W\d_]{3}\W{0,3}$|[^\W\d_][^\w\s]{1,2}$", before)) and not _UNIT.search(before):
                return True
    return False


def _maybe_footnote(el, block, price: tuple, notes: Callable[[], bool]) -> bool:
    """Whether a small number behind an amount may point to a note: "$1099" or "It cost $450." with a small 12."""
    whole, point = price
    cents, high = int(el.text.strip(" \n.,")), _is_high(el)
    if _NOTE.search(f"{el.get('class')} {el.get('id')}") or any(up.tag == "a" and "#" in (up.get("href") or "") for up in el.iterancestors()):
        return True
    if point and point in whole:
        return True  # "$1,250," has its point already; that is the end of a clause
    text = _begins(block, 200)
    long = len("".join(text.split())) > 40
    if len(text) < 40 and _ONLY_PRICE.fullmatch(text):  # nothing but a price; in a table it can be an amount with its note
        inside = [el, *el.iterancestors()]
        cell = next((n for n, up in enumerate(inside) if up.tag in ("td", "th")), 0)
        if not high or not cell or any(re.search(r"price|preis|prix|precio|pre[cç]o|prijs|prezzo", up.get("class") or "", re.I) for up in inside[:cell + 1]):
            return False
    if cents in _USUAL:  # a small 49 behind "In 1998 it cost $1,250."
        return high and notes() and (not point or long)
    return long or 9 < cents < 20 or cents < 40 and cents % 5 != 0 and cents % 10 != 9 or high and notes()


def _looks_other(el, gap) -> bool:
    """Whether a piece is set in another way than what stands before it. Word processors cut a number into pieces too:
    these are alike, or differ in a class such as "c4" that says nothing."""
    if el.tag in ("small", "sup"):
        return True
    names, style = _NO_NAME.sub("", el.get("class") or "").split(), el.get("style") or ""
    return bool(names) and (gap is None or el.get("class") != gap.get("class")) \
        or bool(_RAISED.search(style)) and (gap is None or style != gap.get("style"))


def _join_cents(doc) -> int:
    done = 0
    notes = functools.cache(lambda: _has_footnotes(doc))
    for el in list(doc.iter(*_PIECES)):
        if len(el) or not (m := _CENTS.fullmatch(el.text or "")):
            continue
        named = bool(_SMALL.search(el.get("class") or ""))
        where = _text_before(el, named)
        if where is None:
            continue
        node, slot = where
        ahead = getattr(node, slot)
        before = _BEFORE.search(ahead[-40:])
        if not before:
            continue
        gap = el.getprevious()
        close = not ahead[-1].isspace() and not el.text[0].isspace() and (gap is None or gap.tail is None or gap is node and slot == "tail")
        sign, whole, point = before.groups()
        if not sign:  # the sign may be a piece of its own, before the number or after the cents
            alone = ahead.strip() == before[0].strip()
            earlier = _text_before(node, named) if slot == "text" and alone else None
            sign = earlier is not None and re.search(rf"{_SIGN}\s*$", getattr(*earlier)[-9:])
        after = _text_after(el)
        behind = not sign and _AFTER.match(after)
        if not sign and not behind or _is_typed(el):
            continue
        pointed = bool(m[1] or point)
        high = _is_high(el)
        if not named and not (pointed and behind and close):
            apart = close and not pointed and _looks_other(el, gap)
            if pointed and not high:
                if not close:
                    continue  # "$29, 45 pieces"
            else:
                block = el
                while block.getparent() is not None and block.tag not in _BLOCKS:
                    block = block.getparent()
                raised = high or close and (el.tag == "small" or _looks_other(el, gap) and _RAISED.search(el.get("style") or ""))
                if not raised or not high and not behind and not _PER.match(after) or re.match(r"\s*%", after) \
                        or _maybe_footnote(el, block, (whole, point), notes):
                    if apart and el.tag != "sup" and not re.match(r"[.,]?\d|k\b|\s*(?:[mb]illion|thousand|bn\b|mio\b|mrd\b)", after, re.I):  # "$50" and "24 months"
                        setattr(node, slot, ahead + " ")
                        done += 1
                    continue
        elif not pointed and re.match(r"\s*%", after):
            if close:
                setattr(node, slot, ahead + " ")
                done += 1
            continue
        if pointed:
            el.text = m[1] + m[2]
        else:  # "1.299" has used the point for its thousands
            el.text = ("," if "." in whole or behind and "," not in whole else ".") + m[2]
        setattr(node, slot, ahead.rstrip())
        if gap is not None and not (gap.tail or "").strip():
            gap.tail = None
        for piece in (el, node if slot == "text" else None):
            if piece is not None and piece.tag in ("sup", "small", "b", "strong", "em", "i") and not len(piece):
                piece.tag = "span"
        done += 1
    return done


def _part(doc) -> int:
    """A space between a price and the price or the word that stands beside it."""
    done = 0
    for el in doc.iter("span", "s", "del", "strike", "ins", "b", "strong", "em", "small", "bdi"):
        nxt = el.getnext()
        if el.tail or nxt is None or not isinstance(nxt.tag, str) or nxt.tag in _BLOCKS or nxt.tag in ("br", "script", "style", "sup"):
            continue
        left, right = _ends(el), _begins(nxt)
        if not left or not right or left[-1].isspace() or right[0].isspace():
            continue
        if _PRICE_END.search(left) and (_PRICE_START.match(right) or re.match(r"[^\W\d_]{3}|\(", right)) \
                or _PRICE_START.match(right) and re.search(r"[^\W\d_]{3}[:)]?$|[a-z][:)]$|\d%$", left):
            if _is_typed(el):
                continue
            el.tail = " "
            done += 1
    return done


_LD = re.compile(r"<script\b[^>]*ld\+json[^>]*>(.*?)</script\s*>", re.I | re.S)
_META = re.compile(r"<meta\b[^>]*>", re.I)
_STORIES = {"Article", "NewsArticle", "BlogPosting"}
_THINGS = {"Product", "ProductGroup", "IndividualProduct", "ProductModel", "Book", "Vehicle", "Car"}
_STATES = {"instock": "in stock", "instoreonly": "in stores only", "onlineonly": "in stock, online only", "limitedavailability": "few left",
           "outofstock": "out of stock", "soldout": "sold out", "preorder": "pre-order", "presale": "pre-order",
           "backorder": "on back order", "discontinued": "discontinued"}


def _kinds(node) -> set:
    kind = node.get("@type")
    return {str(k).rsplit("/", 1)[-1] for k in (kind if isinstance(kind, list) else [kind])}


def _things(node, depth: int = 0):
    """The products that a page's data is about, not the ones it lists beside them."""
    if depth > 4:
        return
    if isinstance(node, list):
        for item in node:
            yield from _things(item, depth + 1)
    elif isinstance(node, dict):
        if _kinds(node) & (_THINGS | _STORIES):
            yield node
        else:
            for key in ("@graph", "mainEntity", "mainEntityOfPage"):
                yield from _things(node.get(key), depth + 1)


_POINT = {"USD", "GBP", "CAD", "AUD", "NZD", "HKD", "SGD", "INR"}  # "1.250" is one and a quarter
_THREE = {"KWD", "BHD", "OMR", "JOD", "TND"}  # their small money is a thousandth


def _number(value, currency: str = "") -> float | None:
    """One amount of money, also as "1.299,00 €"; None for anything that is not clearly one."""
    if isinstance(value, (int, float)):
        number = float(value) if abs(value) < 1e12 else 0
    else:
        text = re.sub(r"^[^\d-]{0,6}(?=\d)|(?<=\d)[^\d]{0,6}$", "", str(value).strip()) if isinstance(value, str) and len(value) < 40 else ""
        if re.fullmatch(r"\d{1,3}(?:([ .,'\u2019\xa0\u202f])\d{3})(?:\1\d{3})*(?:(?!\1)[.,]\d{1,2})?", text) \
                and not (currency in _THREE | _POINT and re.fullmatch(r"\d+\.\d{3}", text)) and not text.startswith("0"):
            whole, _, small = re.fullmatch(r"(.*?)(?:([.,])(\d{1,2}))?", text).groups()
            text = re.sub(r"\D", "", whole) + "." + (small or "0")
        elif re.fullmatch(r"\d{1,2}(?:,\d\d)+,\d{3}(?:\.\d+)?", text):  # 1,29,900 in India
            text = text.replace(",", "")
        elif re.fullmatch(r"\d+,\d{1,2}", text):
            text = text.replace(",", ".")
        elif not re.fullmatch(r"\d+(?:\.\d+)?", text):
            return None
        number = float(text)
    return number if .005 <= number < 1e10 else None


def _currency(value) -> str:
    return str(value).strip().upper() if re.fullmatch(r"\s*[A-Za-z]{3}\s*", str(value or "")) else ""


def _offers(node, depth: int = 0):
    if depth > 4:
        return
    if isinstance(node, list):
        for item in node:
            yield from _offers(item, depth + 1)
    elif isinstance(node, dict):
        yield node
        yield from _offers(node.get("offers"), depth + 1)


def offer(html: str) -> dict | None:
    """What the page tells search engines about its product: {"low", "high", "currency", "state", "free"}, each may be missing.
    None when the page is not about one product."""
    things = []
    for text in _LD.findall(html):
        try:
            things += list(_things(json.loads(text, strict=False)))
        except ValueError:
            continue
    meta = {}
    for tag in _META.findall(html):
        name = re.search(r"(?:property|itemprop|name)\s*=\s*[\"']?([\w:]+)", tag)
        content = re.search(r"content\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", tag)
        if name and content:
            meta.setdefault(name[1].lower(), content[1] or content[2] or "")
    if any(_kinds(t) & _STORIES for t in things) or not things and meta.get("og:type", "").lower() == "article":
        return None  # a text about a product
    if not things:
        value = meta.get("product:price:amount") or meta.get("og:price:amount")
        if value is None and meta.get("og:type", "").lower() not in ("product", "og:product", "product.item"):
            return None
        found = {"currency": _currency(meta.get("product:price:currency") or meta.get("og:price:currency"))}
        if number := _number(value or "", found["currency"]):
            found["low"] = found["high"] = number
        return found
    if len({str(t.get("name")) for t in things}) > 1 and not any("ProductGroup" in _kinds(t) for t in things):
        return None  # a list of products
    offers = []
    for thing in things:
        offers += _offers(thing.get("offers"))
        for one in thing.get("hasVariant") or [] if isinstance(thing.get("hasVariant"), list) else []:
            if isinstance(one, dict):
                offers += _offers(one.get("offers"))
    named = {_currency(x.get("priceCurrency")) for one in offers for spec in [one.get("priceSpecification")]
             for x in (one, *(spec if isinstance(spec, list) else [spec])) if isinstance(x, dict)} - {""}
    usual = named.pop() if len(named) == 1 else ""  # the offers inside an offer do not repeat its currency
    prices, states, free = {}, set(), False  # currency -> amounts
    for one in offers:
        specs = one.get("priceSpecification")
        specs = [x for x in (specs if isinstance(specs, list) else [specs]) if isinstance(x, dict)
                 and not re.search(r"ListPrice|Strikethrough|SRP", str(x.get("priceType")), re.I)]
        spec = specs[0] if specs else {}
        currency = _currency(one.get("priceCurrency") or spec.get("priceCurrency")) or usual
        amounts = [one[k] for k in ("price", "lowPrice", "highPrice") if one.get(k) not in (None, "")] or [spec.get("price", "")]
        free = free or any(re.fullmatch(r"0(?:\.0+)?", str(x)) for x in amounts)
        prices.setdefault(currency, []).extend(filter(None, (_number(x, currency) for x in amounts)))
        state = re.sub(r"[^a-z]", "", str(one.get("availability") or "").rsplit("/", 1)[-1].lower())
        if state in _STATES:
            states.add(_STATES[state])
    prices = {currency: amounts for currency, amounts in prices.items() if amounts}
    found = {"currency": next(iter(prices), "")}
    if len(prices) == 1:
        found["low"], found["high"] = min(prices[found["currency"]]), max(prices[found["currency"]])
    elif free:
        found["free"] = True
    if len(states) == 1:
        found["state"] = states.pop()
    return found


_PRICES = re.compile(rf"(?<!\\)(?:{_SIGN}\s?\*{{0,2}}\d|\d\*{{0,2}}\s?(?:{_SIGN}|kr\b|zł|Kč|Ft\b|lei\b|руб)|\d円"
                     rf"|\b(?:[A-Z]{{3}}|Rs\.?|kr\.?)\s?\d[\d.,]*[.,]\d\d\b|\d[.,]\d\d\s?[A-Z]{{3}}\b)")
_NOT_ITS = re.compile(rf"(?:\bover|\babove|\borders?(?: of)?|\bspend|\bminimum(?: of)?|\bab|\bdès)\W{{1,3}}(?:{_SIGN}\s?\d[\d.,]*|\d[\d.,]*\s?{_SIGN})", re.I)


def has_price(text: str) -> bool:
    """Whether a text names a price; "free delivery over $35" is none."""
    return bool(_PRICES.search(_NOT_ITS.sub("", text)))


def line(found: dict) -> str:
    """One line with the price from the page's data."""
    def money(value: float) -> str:
        return f"{value:,.2f}" + (f" {found['currency']}" if found.get("currency") else "")

    price = money(found["low"]) if found["low"] == found["high"] else f"{found['low']:,.2f} to {money(found['high'])}"
    return f"Price: {price}" + (f", {found['state']}" if found.get("state") else "") + " (from the data the page publishes for search engines)"


def add_line(text: str, found: dict) -> str:
    """The text with that line under its title."""
    title = re.search(r"^# .*$", text, re.M)
    if not title:
        return f"{line(found)}\n\n{text}"
    return f"{text[:title.end()]}\n\n{line(found)}{text[title.end():]}"
