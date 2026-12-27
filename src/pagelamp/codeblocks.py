"""Keep code blocks whole through the article extractor.

trafilatura takes a <pre> for code only when it holds certain child elements, throws away
every <figure> with the code in it, drops blank lines inside code, and turns inline code that
wraps over two lines into a block. It also leaves out a block or a sentence that says the same
as an earlier one ("The output is similar to this:"), option names whose id holds a word such as
"author", and notes whose class holds "expand". mark_code() writes all code in the one form it keeps and
marks where each block starts and ends; unmark_code() turns the marks into clean fences.
"""

from __future__ import annotations

import re
import string
from urllib.parse import quote

# Aegean word dividers: characters that the extractor keeps and that pages do not use.
_START, _END, _BLANK = "\U00010100", "\U00010101", "\U00010102"
_ZERO, _ONE = "\U00010107", "\U00010108"  # digits of the number that keeps equal texts apart
_MARKS = re.compile(f"[{_START}{_END}{_BLANK}{_ZERO}{_ONE}]")
_LANGUAGE = re.compile(r"(?:^|\s)(?:(?:language|lang|highlight-source|highlight)-|brush:\s*)([\w+#.-]+)")
_NO_LANGUAGE = {"text", "none", "plain", "plaintext", "default", "source", "notranslate", "nohighlight"}
_BOX_TEXT = 60  # characters beside the code in a box that holds nothing else, such as a file name
_BOX_PARTS = 30
_BOXES = 6
_BOX_CONTENT = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "dl", "table", "blockquote"}
_MENU_TEXT = 300  # the extractor drops a box with links and less text than this
_BUTTON = re.compile(r"[^\W\d_]*(?:\s+[^\W\d_]+)?")  # at most two words: "Run", "View raw"
_MANY_LINKS = 60
_NOT_CODE = {"button", "option", "script", "select", "style", "svg", "template", "textarea"}
_HIDDEN = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_LINES = {"div", "li", "p", "tr"}
_LINE_CLASSES = {"line", "token-line", "code-line", "ec-line", "cm-line", "highlight-line"}
_INLINE = {"a", "b", "em", "font", "i", "span", "strong", "tt"}
_LAYOUT = {"ol", "table", "tbody", "tr", "ul"}  # white space right inside these is not code
_GUTTER = re.compile(r"gutter|line-?no|line-?num|(?:^|\s)ln(?:\s|$)", re.I)
_NOTE = re.compile(r"callout|admonition", re.I)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_XML = re.compile(r"\A\s*<\?xml[^>]*>")  # lxml refuses text that names an encoding


def _language(pre) -> str:
    """The language a page names on the block, on its <code> or on the box around it."""
    around = [pre, *pre.iter("code"), *list(pre.iterancestors())[:2]]
    for el in around:
        m = _LANGUAGE.search(el.get("class") or "")
        name = (m[1] if m else el.get("data-lang") or el.get("data-language") or "").lower()
        if name and name not in _NO_LANGUAGE and re.fullmatch(r"[\w+#.-]{1,20}", name):
            return name
    return ""


def _not_shown(el) -> bool:
    return el.get("hidden") is not None or bool(_HIDDEN.search(el.get("style") or ""))


def _is_line_number(el) -> bool:
    """The number that a highlighter puts beside a line, in a cell or an element of its own."""
    if el.tag != "td" and not _GUTTER.search(el.get("class") or ""):
        return False
    if el.tag == "td" and (el.getparent() is None or len(el.getparent()) < 2 or el.getprevious() is not None):
        return False
    numbers = el.text_content().split()
    return not numbers or all(n.isdecimal() for n in numbers)


def _code_text(pre) -> str:
    """The code as a reader sees it, with a newline after every element that holds one line."""
    if _not_shown(pre):
        return ""
    parts: list[str] = []
    starts: list[int] = []
    ends = True  # the text so far ends with a newline
    stack: list[tuple[str, object]] = [("open", pre)]

    def add(text: str) -> None:
        nonlocal ends
        if text:
            parts.append(text)
            ends = text.endswith("\n")

    while stack:
        step, el = stack.pop()
        line = el is not pre and (
            el.tag in _LINES or bool(_LINE_CLASSES & set((el.get("class") or "").split())))
        if step == "tail":
            tail = (el.tail or "").replace("\r\n", "\n")
            if not tail.strip() and (el.getparent().tag in _LAYOUT or el.tag in _LINES):
                continue
            add(tail.removeprefix("\n") if line else tail)
        elif step == "close":
            if len(parts) == starts.pop() or not ends:
                add("\n")
        elif el.tag == "br":
            before = el.getprevious()  # the element of a line already ends it
            if before is None or (before.tail or "").strip() or before.tag not in _LINES \
                    and not _LINE_CLASSES & set((before.get("class") or "").split()):
                add("\n")
        elif isinstance(el.tag, str) and el.tag not in _NOT_CODE and (
                el is pre or not _not_shown(el) and not _is_line_number(el)):
            if line:
                if not ends:
                    add("\n")
                starts.append(len(parts))
                stack.append(("close", el))
            if el.tag not in _LAYOUT or (el.text or "").strip():
                add((el.text or "").replace("\r\n", "\n"))
            for child in reversed(el):
                stack += [("tail", child), ("open", child)]
    text = _CONTROL.sub("", "".join(parts)).replace("\xa0", " ")
    lines = [line.rstrip() for line in text.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _counts_up(cell) -> bool:
    numbers = cell.text_content().split()
    if len(numbers) < 2 and cell.find(".//pre") is None and not _GUTTER.search(cell.get("class") or ""):
        return False  # one number in a plain cell can be data
    return bool(numbers) and all(n.isdecimal() and len(n) < 9 for n in numbers) and all(
        int(b) == int(a) + 1 for a, b in zip(numbers, numbers[1:]))


def _unwrap_number_tables(doc) -> None:
    """A highlighter's table with line numbers in one cell and the code in the other."""
    for table in list(doc.iter("table")):
        cells = list(table.iter("td"))
        if len(cells) != 2 or table.getparent() is None or table.find(".//caption") is not None:
            continue
        pre = cells[1].find(".//pre")
        if pre is None or not _counts_up(cells[0]) \
                or "".join(cells[1].text_content().split()) != "".join(pre.text_content().split()):
            continue
        pre.tail, table.tail = table.tail, None
        table.getparent().replace(table, pre)


def _is_short(box) -> bool:
    size = 0
    for text in box.itertext():
        size += len(text)
        if size > _MENU_TEXT:
            return False
    return True


def _drop_buttons(pre) -> None:
    """Links such as "Run" or "Copy" in the box around a block. The extractor takes a box with
    a link and little text for a menu and drops it, the code included."""
    links = []
    for box in list(pre.iterancestors())[:_BOXES]:
        if box.tag not in ("div", "figure", "section"):
            break
        found = []
        size = 0
        walk = [box]
        while walk:  # stops early, because many blocks can share one large box
            el = walk.pop()
            if el is pre or not isinstance(el.tag, str):
                continue
            if el.tag in _BOX_CONTENT or el.tag == "pre" or len(el) > _BOX_PARTS or size > _BOX_TEXT:
                size = _BOX_TEXT + 1
                break
            if el.tag == "a":
                found.append(el)
            size += len("".join((el.text or "").split()))
            for child in el:
                size += len("".join((child.tail or "").split()))
                walk.append(child)
        if size > _BOX_TEXT:
            if not _is_short(box):
                break
            if box.tag == "div" and box.find(".//a") is not None:
                box.drop_tag()  # its paragraphs and the code are then judged one by one
            continue
        links = found
    for a in links:
        around = a.getparent()
        alone = not (around.text or "").strip() and not any((el.tail or "").strip() for el in around)
        text = a.text_content().strip()
        a.drop_tree() if alone and _BUTTON.fullmatch(text) else a.drop_tag()


def _in_sentence(el) -> bool:
    """False for code on its own, which pages without <pre> show over several lines."""
    while True:
        around = el.getparent()
        if around is None:
            return False
        before = el.getprevious()
        if before is not None or el.getnext() is not None or (el.tail or "").strip() or (around.text or "").strip():
            return True
        if around.tag not in _INLINE:
            return False
        el = around


def _keep_apart(n: int) -> str:
    return format(n, "b").replace("0", _ZERO).replace("1", _ONE)


def _keep_notes(doc) -> None:
    """Take away the ids and classes that make the extractor drop terms and boxed notes."""
    for term in list(doc.iter("dt")):
        term.attrib.pop("id", None)
        term.attrib.pop("class", None)
        for el in list(term.iter("span", "time", "a")):
            if _not_shown(el):
                el.drop_tree()
            elif el.tag != "a":
                el.drop_tag()
            elif el.text_content().strip() in ("", "#", "¶"):  # a link to the term itself
                el.drop_tree()
    for term in list(doc.iter("dt")):
        first, about = term.getprevious(), term.getnext()
        while about is not None and about.tag == "dt":
            about = about.getnext()
        if about is not None and about.tag == "dd" and first is not None and first.tag == "dt" \
                and not (first.tail or "").strip() and first.text_content().strip():
            if len(first):  # "-m" and "--merge" for one description
                first[-1].tail = (first[-1].tail or "").rstrip()
            else:
                first.text = (first.text or "").rstrip()
            term.text = ", " + (term.text or "").lstrip()
            term.tag = "span"
            first.append(term)
            term.drop_tag()
    for term in list(doc.iter("dt")):
        if term.find("code") is not None and term.find(".//p") is None:
            line = term.makeelement("p")
            line.text, term.text = term.text, None
            line.extend(list(term))
            term.append(line)
    for box in list(doc.iter("div")):  # "Changed in version 3.15" in a box of its own
        if box.getparent() is not None and box.getparent().tag == "dd" and len(box) \
                and all(el.tag == "p" and not (el.tail or "").strip() for el in box) \
                and not (box.text or "").strip() and not _not_shown(box):
            box.drop_tag()
    for box in doc.iter("div", "aside", "section"):
        if _NOTE.search(box.get("class") or ""):
            box.attrib.pop("class")
    for box in list(doc.iter("blockquote")):  # Sphinx indents the members of a class this way
        boxes = [box]
        while len(boxes[-1]) == 1 and boxes[-1][0].tag == "div":
            boxes.append(boxes[-1][0])
        if len(boxes[-1]) and all(el.tag == "dl" for el in boxes[-1]):
            for el in boxes:
                el.drop_tag()  # inside a list item the extractor loses a list that stands in a box


def _plain_links(html: str, doc) -> str:
    """Links written in Arabic, Chinese and so on stay readable; lxml writes them in %-codes."""
    plain = {quote(link, safe=string.punctuation): link
             for link in doc.xpath("//a/@href") if not link.isascii() and '"' not in link}
    return re.sub(r'(?<= href=")[^"]*%[^"]*', lambda m: plain.get(m[0].replace("&amp;", "&"), m[0]).replace(
        "&", "&amp;") if "&" in m[0] else plain.get(m[0], m[0]), html) if plain else html


def _on_one_line(box) -> None:
    """A line break inside a heading or a word of code would cut its Markdown in two."""
    for el in box.iter():
        el.text = re.sub(r"\s*\n\s*", " ", el.text or "")
        if el is not box:
            el.tail = re.sub(r"\s*\n\s*", " ", el.tail or "")


def _letters(box) -> str:
    return re.sub(r"[\W_]+", "", box.text_content())


def mark_code(html: str) -> str:
    """The page with its code in the form that the extractor keeps."""
    if "<pre" not in html and "<code" not in html or _MARKS.search(html):
        return html
    import lxml.html
    from lxml import etree

    try:
        doc = lxml.html.fromstring(_XML.sub("", html))
    except Exception:
        return html
    _unwrap_number_tables(doc)
    _keep_notes(doc)
    for title in list(doc.iter("h1", "h2", "h3", "h4", "h5", "h6")):
        for br in title.findall(".//br"):
            br.tail = " " + (br.tail or "")
            br.drop_tag()
        _on_one_line(title)
        if title.getparent() is not None and title.getparent().tag == "summary":
            title.getparent().drop_tag()  # it would become a heading inside a heading
        beside = title.getnext()
        if beside is not None and beside.tag == "a" and title.get("id") and beside.get("href") == "#" + title.get("id"):
            beside.drop_tree()  # a "Section titled ..." link to this heading
        for link in title.findall(".//a[@href]"):
            if link.get("href").startswith("#"):
                words = _letters(link)
                if link.get("aria-hidden") == "true" or not words:
                    link.drop_tree()  # a sign or a "TOC" beside the title
                elif 2 * len(words) > len(_letters(title)):
                    link.drop_tag()  # the title links to itself
        title.text = (title.text or "").lstrip()
        if len(title):
            title[-1].tail = (title[-1].tail or "").rstrip()
    for code in list(doc.iter("code")):
        if any(el.tag == "pre" for el in code.iterancestors()) or code.getparent() is None:
            continue
        if code.find(".//pre") is not None:
            code.drop_tag()  # <code><pre>
        elif code.find(".//br") is None:
            if len(code) and not any(el.tag == "a" or el.tag in _NOT_CODE or _not_shown(el) for el in code.iter()):
                text = code.text_content()  # the extractor puts words of nested elements out of order
                for el in list(code):
                    code.remove(el)
                code.text = text
            if _in_sentence(code) or "\n" not in code.text_content().strip():
                _on_one_line(code)
    for pre in list(doc.iter("pre")):
        if pre.getparent() is not None and pre.getparent().tag == "pre":
            pre.drop_tag()  # <pre><pre>
    count, before = 0, ""
    for pre in list(doc.iter("pre")):
        above = list(pre.iterancestors())
        if any(el.tag in ("table", "pre") for el in above):
            continue
        if len(pre.xpath(".//a[@href]")) > _MANY_LINKS:
            continue  # a document set in <pre>, such as a man page; its links matter
        text, language = _code_text(pre), _language(pre)
        if not text:
            continue
        _drop_buttons(pre)
        for el in above:
            if el.tag == "figure":
                el.tag = "div"
                for caption in el.iter("figcaption"):
                    caption.tag = "p"
        # The number keeps a step that comes twice. Copies are left to the extractor: hidden ones
        # and the same code twice in a row, for wide and narrow screens.
        lead = pre.getprevious() if pre.getprevious() is not None else pre.getparent().getprevious()
        if lead is not None and (lead.tag != "p" or not lead.text_content().strip()):
            lead = None
        copy = any(_not_shown(el) for el in above)
        if not copy and (text != before or lead is not None):
            count += 1
            if lead is not None and len(lead):
                lead[-1].tail = (lead[-1].tail or "") + _keep_apart(count)
            elif lead is not None:
                lead.text += _keep_apart(count)
        number = "" if copy else _keep_apart(count)
        before = text
        tail = pre.tail
        pre.clear()
        pre.tail = tail
        code = etree.SubElement(pre, "code")
        if language:
            code.set("class", f"language-{language}")
        code.text = _START + number + text.replace("\n\n", f"\n{_BLANK}\n").replace("\n\n", f"\n{_BLANK}\n") + _END + "\n"
    return _plain_links(lxml.html.tostring(doc, encoding="unicode"), doc)


_BLOCK = re.compile(
    rf"^(?P<quote>(?:> ?)*)(?P<before>[^\n]*?)(?P<open>`{{3,}})(?P<language>[^\n`]*)\n(?:> ?)*{_START}[{_ZERO}{_ONE}]*"
    rf"(?P<code>[^{_START}{_END}]*){_END}\n(?:> ?)*(?P<close>`{{3,}})[ \t]*\n?(?:(?:> ?)*\n)?", re.M)


def _block(m: re.Match) -> str:
    quote, bare = m["quote"], m["quote"].rstrip()
    # The fence can stand right behind inline code: "`lamp````" ends the one and opens the other.
    before = (m["before"] + "`" * (len(m["open"]) - len(m["close"]))).rstrip()
    lead = f"{quote}{before}\n{bare}\n" if before else ""
    return f"{lead}{quote}{m['close']}{m['language']}\n{quote}{m['code']}\n{quote}{m['close']}\n{bare}\n"


def unmark_code(md: str) -> str:
    """The extractor's Markdown with every fence on a line of its own and the marks gone."""
    if not _MARKS.search(md):
        return md
    return _MARKS.sub("", _BLOCK.sub(_block, md)).rstrip()
