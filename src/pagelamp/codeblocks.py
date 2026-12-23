"""Keep code blocks whole through the article extractor.

trafilatura takes a <pre> for code only when it holds certain child elements, throws away
every <figure> with the code in it, drops blank lines inside code, and turns inline code that
wraps over two lines into a block. mark_code() writes all code in the one form it keeps and
marks where each block starts and ends; unmark_code() turns the marks into clean fences.
"""

from __future__ import annotations

import re

# Aegean word dividers: characters that the extractor keeps and that pages do not use.
_START, _END, _BLANK = "\U00010100", "\U00010101", "\U00010102"
_MARKS = re.compile(f"[{_START}{_END}{_BLANK}]")
_LANGUAGE = re.compile(r"(?:^|\s)(?:(?:language|lang|highlight-source|highlight)-|brush:\s*)([\w+#.-]+)")
_NO_LANGUAGE = {"text", "none", "plain", "plaintext", "default", "source", "notranslate", "nohighlight"}
_BOX_TEXT = 60  # characters beside the code in a box that holds nothing else, such as a file name
_MANY_LINKS = 60
_NOT_CODE = {"button", "script", "style", "svg", "template"}
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_XML = re.compile(r"\A\s*<\?xml[^>]*>")  # lxml refuses text that names an encoding
_NUMBERS = re.compile(r"[\s\d]*\d[\s\d]*")


def _language(pre) -> str:
    """The language a page names on the block, on its <code> or on the box around it."""
    around = [pre, *pre.iter("code"), *list(pre.iterancestors())[:2]]
    for el in around:
        m = _LANGUAGE.search(el.get("class") or "")
        name = (m[1] if m else el.get("data-lang") or el.get("data-language") or "").lower()
        if name and name not in _NO_LANGUAGE and re.fullmatch(r"[\w+#.-]{1,20}", name):
            return name
    return ""


def _code_text(pre) -> str:
    parts: list[str] = []
    stack: list[tuple[str, object]] = [("open", pre)]
    while stack:
        step, el = stack.pop()
        if step == "tail":
            parts.append(el.tail or "")
        elif isinstance(el.tag, str) and el.tag not in _NOT_CODE:
            parts.append(el.text or "")
            for child in reversed(el):
                stack += [("tail", child), ("open", child)]
    text = _CONTROL.sub("", "".join(parts)).replace("\r\n", "\n").replace("\xa0", " ")
    lines = [line.rstrip() for line in text.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _unwrap_number_tables(doc) -> None:
    """A highlighter's table with line numbers in one cell and the code in the other."""
    for table in list(doc.iter("table")):
        blocks = list(table.iter("pre"))
        code = [pre for pre in blocks if not _NUMBERS.fullmatch(pre.text_content())]
        if len(blocks) == 2 and len(code) == 1 and table.getparent() is not None \
                and len(list(table.iter("td"))) == 2:
            pre = code[0]
            pre.tail = table.tail
            table.tail = None
            table.getparent().replace(table, pre)


def _drop_buttons(pre) -> None:
    """Links such as "Run" or "Copy" in the box around a block. The extractor takes a box with
    a link and little text for a menu and drops it."""
    for box in list(pre.iterancestors())[:3]:
        if box.tag not in ("div", "figure"):
            return
        links = [a for a in box.iter("a") if pre not in a.iterancestors()]
        rest = re.sub(r"\s+", "", box.text_content())
        if len(rest) - len(re.sub(r"\s+", "", pre.text_content())) > _BOX_TEXT:
            return
        for a in links:
            a.drop_tag() if len(a.text_content().split()) > 2 else a.drop_tree()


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
    for code in list(doc.iter("code")):
        if code.find(".//br") is None and not any(el.tag == "pre" for el in code.iterancestors()):
            for el in code.iter():
                el.text = re.sub(r"\s*\n\s*", " ", el.text or "")
                if el is not code:
                    el.tail = re.sub(r"\s*\n\s*", " ", el.tail or "")
    for pre in list(doc.iter("pre")):
        above = list(pre.iterancestors())
        if any(el.tag in ("table", "pre") for el in above):
            continue
        if len(pre.xpath(".//a[@href]")) > _MANY_LINKS:
            continue  # a document set in <pre>, such as a man page; its links matter
        text, language, tail = _code_text(pre), _language(pre), pre.tail
        if not text:
            continue
        _drop_buttons(pre)
        for el in above:
            if el.tag == "figure":
                el.tag = "div"
                for caption in el.iter("figcaption"):
                    caption.tag = "p"
        pre.clear()
        pre.tail = tail
        code = etree.SubElement(pre, "code")
        if language:
            code.set("class", f"language-{language}")
        code.text = _START + text.replace("\n\n", f"\n{_BLANK}\n").replace("\n\n", f"\n{_BLANK}\n") + _END + "\n"
    return lxml.html.tostring(doc, encoding="unicode")


_BLOCK = re.compile(
    rf"^(?P<quote>(?:> ?)*)(?P<before>[^\n]*?)(?P<open>`{{3,}})(?P<language>[^\n`]*)\n(?:> ?)*{_START}"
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
