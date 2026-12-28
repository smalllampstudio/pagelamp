"""The numbers of Word's numbered paragraphs. The converter starts every list at 1, also one that
goes on after a paragraph, and the numbers are in no text of the file: they are counted here."""
from __future__ import annotations

import io
import re
import zipfile

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MARK = "\U0001013b"
_DEEPER = re.compile(r"list (?:bullet|number) ([2-5])", re.I)  # Word's own styles for a list inside a list
_NUMBER = re.compile(f"{_MARK}(\\d+){_MARK}")


def rewrite(body: bytes, changed: dict[str, bytes]) -> bytes:
    """A copy of a zip file with some of its parts replaced."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(body)) as z, zipfile.ZipFile(out, "w") as new:
        for info in z.infolist():
            new.writestr(info.filename, changed.get(info.filename) or z.read(info.filename))
    return out.getvalue()


def _parse(data: bytes):
    from lxml import etree

    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True))


def _val(el, path: str) -> str | None:
    found = el.find("/".join(_W + p for p in path.split("/")))
    return None if found is None else found.get(_W + "val")


def _int(value: str | None, default: int = 0) -> int:
    return int(value) if value and re.fullmatch(r"\d{1,6}", value) else default


def mark_numbers(body: bytes) -> bytes:
    """The Word file with its number in front of the text of every numbered paragraph."""
    from lxml import etree

    with zipfile.ZipFile(io.BytesIO(body)) as z:
        names = z.namelist()
        if "word/numbering.xml" not in names:
            return body
        numbering, doc = _parse(z.read("word/numbering.xml")), _parse(z.read("word/document.xml"))
        styles = _parse(z.read("word/styles.xml")) if "word/styles.xml" in names else None
    levels: dict[str, dict[int, tuple[bool, int]]] = {}  # abstract list -> level -> (a number?, first)
    for a in numbering.iter(_W + "abstractNum"):
        levels[a.get(_W + "abstractNumId")] = {
            _int(lvl.get(_W + "ilvl")): (_val(lvl, "numFmt") not in ("bullet", "none", None), _int(_val(lvl, "start"), 1))
            for lvl in a.iter(_W + "lvl")}
    lists = {n.get(_W + "numId"): (_val(n, "abstractNumId"), {
        _int(o.get(_W + "ilvl")): _int(_val(o, "startOverride"), 1) for o in n.iter(_W + "lvlOverride") if _val(o, "startOverride")})
        for n in numbering.iter(_W + "num")}
    by_style: dict[str, tuple[str | None, str | None]] = {}
    parent: dict[str, str | None] = {}
    inside: dict[str, int] = {}
    for style in styles.iter(_W + "style") if styles is not None else ():
        name = style.get(_W + "styleId")
        by_style[name] = (_val(style, "pPr/numPr/numId"), _val(style, "pPr/numPr/ilvl"))
        parent[name] = _val(style, "basedOn")
        if m := _DEEPER.fullmatch(_val(style, "name") or ""):
            inside[name] = int(m[1]) - 1

    count: dict[str, dict[int, int]] = {}
    seen: set[tuple[str, int]] = set()
    marked = moved = False
    above: list[int] = []  # how far in the styles of the list items right above are
    before: list[int] = []  # the same, for the items in front of a paragraph between them
    outer = 0  # levels without an item since that paragraph
    for p in doc.iter(_W + "p"):
        num, depth = _val(p, "pPr/numPr/numId"), _val(p, "pPr/numPr/ilvl")
        name = style = _val(p, "pPr/pStyle")
        for _ in range(10):
            if num is not None or name is None:
                break
            num, styled = by_style.get(name, (None, None))
            depth = depth or styled
            name = parent.get(name)
        if num not in lists:
            above, before, outer = [], above or before, 0
            continue
        deep = inside.get(style, 0) if _val(p, "pPr/numPr/numId") is None else _int(depth)
        if not above and before and before[-1] == deep:  # goes on after a note or a picture
            above, outer = before, len(before) - 1
        above, before = [*(d for d in above if d < deep), deep], []
        outer = min(outer, len(above) - 1)
        if _val(p, "pPr/numPr/numId") is None:  # its style makes it a list
            if style in inside and not _int(depth) and len(above) > 1:  # "List Bullet 2" is a list of its own, only set further in
                depth = str(len(above) - 1)
                for at in (len(above) - 1, len(above) - 1 - outer):
                    moved = _add_level(numbering, lists[num][0], levels, at) or moved
            made = etree.Element(_W + "numPr")
            etree.SubElement(made, _W + "ilvl").set(_W + "val", str(max(0, _int(depth) - outer)))
            etree.SubElement(made, _W + "numId").set(_W + "val", num)
            p.find(_W + "pPr").append(made)
        kind, begin = lists[num]
        at = _int(depth)
        numbered, first = levels.get(kind, {}).get(at, (False, 1))
        now = count.setdefault(kind, {})
        if at in begin and (num, at) not in seen:
            now.pop(at, None)
            first = begin[at]
        seen.add((num, at))
        now[at] = now[at] + 1 if at in now else first
        for deeper in [d for d in now if d > at]:
            del now[deeper]
        if numbered:
            run = etree.Element(_W + "r")
            etree.SubElement(run, _W + "t").text = f"{_MARK}{now[at]}{_MARK}"
            properties = p.find(_W + "pPr")
            p.insert(0 if properties is None else list(p).index(properties) + 1, run)
            marked = True
    if not marked and not moved:
        return body
    changed = {"word/document.xml": doc} | ({"word/numbering.xml": numbering} if moved else {})
    return rewrite(body, {name: etree.tostring(root, encoding="UTF-8", xml_declaration=True) for name, root in changed.items()})


def _add_level(numbering, kind: str | None, levels: dict, at: int) -> bool:
    """Give a list with one level the same level again, further in."""
    import copy

    known = levels.get(kind) or {}
    if at in known or 0 not in known:
        return at in known
    for a in numbering.iter(_W + "abstractNum"):
        if a.get(_W + "abstractNumId") == kind:
            first = next(lvl for lvl in a.iter(_W + "lvl") if _int(lvl.get(_W + "ilvl")) == 0)
            deeper = copy.deepcopy(first)
            deeper.set(_W + "ilvl", str(at))
            first.addnext(deeper)
            known[at] = known[0]
            return True
    return False


def set_numbers(root) -> None:
    """Take the marked numbers out of the converted text and give them to the lists."""
    for ol in list(root.iter("ol")):
        due = None
        for li in list(ol.findall("li")):
            m = _NUMBER.search(li.text or "") or next((m for el in li.iter() if (m := _NUMBER.match(el.text or ""))
                                                       and next(el.iterancestors("li"), el) in (li, el)), None)
            if m is None:
                continue
            number = int(m[1])
            if due is None:
                ol.set("start", str(number - sum(1 for _ in li.itersiblings("li", preceding=True))))
            elif number != due:  # another list begins here
                rest = ol.makeelement("ol", {"start": str(number)})
                rest.tail, ol.tail = ol.tail, None
                ol.addnext(rest)
                rest.extend([li, *li.itersiblings()])
                ol = rest
            due = number + 1
    for el in root.iter():
        if isinstance(el.tag, str):
            el.text = _NUMBER.sub("", el.text) if el.text else el.text
            el.tail = _NUMBER.sub("", el.tail) if el.tail else el.tail
