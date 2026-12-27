"""Write one part of a web page as Markdown.

Every element is written once, in page order, by the function for its kind. Nothing is looked up
again or repaired afterwards. What belongs to the page is decided before, in regions.py.
"""
from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urljoin, urlsplit

from .codeblocks import _code_text, _language
from .hidden import looks_like_instruction
from .tables import CELL_LINE

BLOCKS = frozenset(
    "address article aside blockquote body center dd details dialog div dl dt fieldset figcaption figure footer form "
    "h1 h2 h3 h4 h5 h6 header hgroup hr li main menu nav ol p pre search section summary table ul "
    "tbody thead tfoot tr td th caption legend".split())
_HOLDERS = frozenset("html body main article section div td th".split())
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
NEVER = frozenset("script style noscript template svg iframe object embed canvas audio video source track input textarea "
                  "select option datalist progress meter map area head title link meta base param frame frameset".split())
# The link to itself that a docs generator puts beside a heading.
SELF_LINKS = frozenset("headerlink hash-link header-anchor sl-anchor-link td-heading-self-link anchor-link heading-anchor "
                       "anchorjs-link headline-anchor permalink heading-link octicon-link".split())
_ICONS = re.compile("[\ue001-\uf8fe]")  # signs that only the icon font of the site can draw
_SIGNS = re.compile(r"[\s#¶§🔗\u200b\ufeff]*$")
_LINE = "\ue000"  # a line break inside running text

_SPACE = re.compile(r"[ \t\r\n\f]+")
_READER_ONLY = re.compile(r"(?:^|\s)(?:sr-only|visually-?hidden|screen-?reader(?:-text|-only)?|a-offscreen|u-hiddenVisually"
                          r"|hidden-visually|assistive-text)(?:\s|$)", re.I)
# What a reader presses. A part that says only this is not content.
CONTROL = re.compile(
    r"\W*(?:share|share (?:this|on|via|to|on other sites|this (?:post|answer|question|page)|link)|link to (?:post|comment)|copy(?: link| code| page)?|"
    r"copied!?|reply(?: with quote)?|quote|report(?: (?:post|this|abuse))?|like|follow|following|save|print|edit|flag|top|back to top|"
    r"go to top|add a comment|improve this (?:answer|question)|cite|permalink|parent|skip to (?:main )?content|skip to (?:footer|navigation)|"
    r"add to (?:cart|bag|basket|wish ?list|favou?rites|compare|list)|quick (?:view|look|shop|add)|compare|buy now|notify me|"
    r"show (?:more|less)|view (?:more|less)|see (?:more|less)|read less|load more|expand|collapse|close|open|menu|search|login|log in|sign in|"
    r"sign up|register|previous|prev|next|loading|submit|cancel|apply|clear(?: all)?|reset|filter|sort(?: by)?|advertisement|anzeige|werbung|publicité|publicidad|pubblicità|advertentie|"
    r"in den warenkorb|merken|teilen|drucken|antworten|zitieren|ajouter au panier|partager|imprimer|répondre|añadir al carrito|"
    r"compartir|responder|aggiungi al carrello|condividi|adicionar ao carrinho|compartilhar)\W*", re.I)
_MORE_HELP = re.compile(r"(?:was|is|did) (?:you find )?this (?:\w+ )?(?:help\w*|useful)(?: to you)?\W*(?:yes|no)?|need (?:more |some )?help\W*|(?:forgot|lost)\b.{0,20}password\W*|"
                        r"have a (?:coupon|promo|discount|gift|voucher).{0,20}|(?:still )?have (?:a |any |more )?questions?\W*|not a member\b.{0,20}|new here\W*", re.I)
_ROW_NAMES = frozenset(("td", "th", "dt"))
_MONEY_ONLY = re.compile(r"~*(?:[$€£¥₹₽₩]|[A-Z]{3}\b)?\s?\d[\d.,' ^~]*[-–]*\s?(?:[$€£¥₹₽₩]|[A-Z]{3}\b|kr\b)?\s?\*?")
_MONEY = re.compile(r"[$€£¥₹₽₩]|\b(?:USD|EUR|GBP|CHF|JPY|kr)\b", re.I)
_FLAT_LIST = 5  # headings h1 to h5 in an item: the list only places cards or posts
_LONG_ADDRESS = 2000


def _classes(el) -> set[str]:
    return set((el.get("class") or "").split())


def _wrap(text: str, mark: str) -> str:
    """Bold or italic, with the spaces outside the marks and every line marked on its own."""
    out = []
    for line in text.split(_LINE):
        core = line.strip()
        if not core or core.startswith(mark) and core.endswith(mark) or not re.search(r"\w", core):
            out.append(line)
            continue
        at = line.index(core[0])
        out.append(line[:at] + mark + core + mark + line[at + len(core):])
    return _LINE.join(out)


def _ticks(code: str) -> str:
    code = " ".join(code.split())
    if not code:
        return ""
    fence = "`" * (max((len(m) for m in re.findall(r"`+", code)), default=0) + 1)
    pad = " " if code[0] == "`" or code[-1] == "`" else ""
    return f"{fence}{pad}{code}{pad}{fence}"


def fenced(code: str, language: str = "") -> str:
    fence = "`" * max(3, max((len(m) for m in re.findall(r"`+", code)), default=0) + 1)
    return f"{fence}{language}\n{code}\n{fence}"


def _tex(el) -> str:
    """The TeX of a <math> element: what the page states, or a plain rendering of its parts."""
    for note in el.iter("annotation"):
        if "tex" in (note.get("encoding") or "").lower() and (note.text or "").strip():
            return " ".join(note.text.split())
    if el.get("alttext") and not looks_like_instruction(el.get("alttext")):
        return " ".join(el.get("alttext").split())
    return " ".join(_mathml(el).split())


def _mathml(el) -> str:
    tag = el.tag if isinstance(el.tag, str) else ""
    if tag in ("annotation", "annotation-xml", ""):
        return ""
    kids = [k for k in el if isinstance(k.tag, str)]
    if not kids:
        return " ".join((el.text or "").split())
    parts = [_mathml(k) for k in kids]
    if tag == "mfrac" and len(parts) == 2:
        return rf"\frac{{{parts[0]}}}{{{parts[1]}}}"
    if tag == "msqrt":
        return rf"\sqrt{{{' '.join(parts)}}}"
    if tag == "mroot" and len(parts) == 2:
        return rf"\sqrt[{parts[1]}]{{{parts[0]}}}"
    if tag in ("msup", "mover") and len(parts) == 2:
        return f"{parts[0]}^{{{parts[1]}}}"
    if tag in ("msub", "munder") and len(parts) == 2:
        return f"{parts[0]}_{{{parts[1]}}}"
    if tag in ("msubsup", "munderover") and len(parts) == 3:
        return f"{parts[0]}_{{{parts[1]}}}^{{{parts[2]}}}"
    if tag == "mtable":
        return r"\begin{matrix} " + r" \\ ".join(parts) + r" \end{matrix}"
    if tag in ("mtr", "mlabeledtr"):
        return " & ".join(parts)
    return " ".join(parts)


def _two_links(before: str, after: str) -> bool:
    """[Home](/)[Docs](/docs), but not type[T]."""
    return after[:1] == "[" and before[-1:] == ")" and "](" in after and "](" in before


def _a_told_item(button, words: str) -> bool:
    """What a plan includes, each point in a button that explains it. Lists of things to press have short names."""
    item = next((up for up in button.iterancestors() if up.tag == "li"), None)
    if item is None or " ".join(item.text_content().split()) != words or item.getparent() is None:
        return False
    texts = [" ".join(k.text_content().split()) for k in item.getparent() if k.tag == "li" and next(k.iter("button"), None) is not None]
    texts = [text for text in texts if text]
    starts = Counter(text.split()[0].lower() for text in texts)
    pairs = Counter(pair for text in texts for pair in set(zip(text.lower().split(), text.lower().split()[1:])))
    if len(texts) > 1 and sum(map(len, texts)) > 80 * len(texts):
        return True  # each is a paragraph
    if len(texts) < 2 or starts.most_common(1)[0][1] > max(1, len(texts) / 2) or max(pairs.values(), default=0) > max(1, .8 * len(texts)) \
            or any(re.search(r"\d of \d+$", text) for text in texts):
        return False  # "Refine by size", "Add to bag", slide 3 of 8
    return sum(len(text.split()) > 3 or len(text) > 30 for text in texts) > len(texts) / 2


class Writer:
    def __init__(self, url: str | None = None, base: str | None = None):
        self.url = url or ""
        self.base = urljoin(self.url, base) if base else self.url
        self.boxes: set = set()  # inline elements that hold blocks
        self.named: set[str] = set()  # addresses that a link with words already leads to

    def write(self, root) -> str:
        if root.tag not in _HOLDERS:  # a table or a list of its own
            holder = root.makeelement("div")
            root.addprevious(holder) if root.getparent() is not None else None
            tail, root.tail = root.tail, None
            holder.append(root)
            holder.tail = tail
            root = holder
        for el in root.iter():
            if isinstance(el.tag, str) and (el.tag in BLOCKS or el.tag == "math" and el.get("display") == "block"):
                up = el.getparent()
                while up is not None and up not in self.boxes:
                    self.boxes.add(up)
                    if up is root:
                        break
                    up = up.getparent()
        self.named = {a.get("href") for a in root.iter("a") if a.get("href") and a.text_content().strip()}
        return "\n\n".join(self._blocks(root)).strip()

    # ---- running text ----

    def _address(self, href: str | None) -> str:
        href = (href or "").strip()
        if not href or len(href) > _LONG_ADDRESS or href.lower().startswith(("javascript:", "data:", "blob:", "about:")):
            return ""
        try:
            address = urljoin(self.base, href)
            urlsplit(address)
        except ValueError:
            return ""
        address = _SPACE.sub("%20", address).replace("<", "%3C").replace(">", "%3E")
        if address.count("(") != address.count(")"):
            address = address.replace("(", "%28").replace(")", "%29")
        return address

    def _skipped(self, el) -> bool:
        """True for what a reader does not see in running text."""
        tag = el.tag
        if not isinstance(tag, str) or tag in NEVER:
            return True
        names = _classes(el)
        if "katex-html" in names or "MathJax_Preview" in names or tag in ("mjx-math", "rp"):
            return True
        if tag == "button":
            words = " ".join(el.text_content().split())
            opens = el.get("aria-expanded") or el.get("aria-controls") or any(a.tag in HEADINGS or a.tag == "summary" for a in el.iterancestors())
            if not opens and (_MORE_HELP.fullmatch(words) or CONTROL.fullmatch(words)):
                return True
            if words.endswith(("?", "？")) and len(words) > 9 or _MONEY.search(words) and re.search(r"\d", words) or any(True for _ in el.iter(*HEADINGS)):
                return False  # a question with its answer below, a plan to choose
            cell = next((up for up in el.iterancestors() if up.tag in _ROW_NAMES), None)
            if cell is not None and " ".join(cell.text_content().split()) == words:
                return False  # the name of a row
            if _a_told_item(el, words):
                return False
            return not opens
        before = el.getprevious()
        if tag == "a" and before is not None and before.tag in HEADINGS and before.get("id") and el.get("href") == "#" + before.get("id"):
            return True  # "Section titled ..."
        beside = [k for k in (el.getprevious(), el.getnext()) if k is not None and isinstance(k.tag, str)]
        if el.get("aria-hidden") == "true" and tag in ("span", "i", "a", "b", "sup"):
            text = el.text_content().strip()
            return not re.search(r"\w", text) or any(_READER_ONLY.search(k.get("class") or "") and k.text_content().strip()
                                                     for k in beside)
        if _READER_ONLY.search(el.get("class") or ""):
            return not (any(k.get("aria-hidden") == "true" for k in beside) or _MONEY.search(el.text_content()[:200])
                        or el.getparent() is not None and _MONEY.search(el.getparent().text_content()[:200]))
        return False

    def _text(self, el) -> str:
        """The running text of an element, its own tag not applied."""
        parts = [el.text or ""]
        for child in el:
            parts.append(self._inline(child))
            parts.append(child.tail or "")
        out = ""
        for part in parts:
            if not part:
                continue
            # "<a>Home</a><a>Docs</a>", "<span>Price</span><span>$5</span>": apart on the screen
            if _two_links(out[-400:], part) or out and out[-1].islower() and _MONEY.match(part):
                out += " "
            out += part
        return out

    def _inline(self, el) -> str:
        if self._skipped(el):
            return ""
        tag = el.tag
        if tag == "br":
            return _LINE
        if tag == "img":
            alt = " ".join((el.get("alt") or "").split())
            names = (el.get("class") or "").lower()
            if looks_like_instruction(alt):
                return ""
            if alt and re.search(r"\b(?:math|tex|latex|mwe-math\S*)\b", names):
                return f"${alt}$"
            return alt if alt and (len(alt) <= 2 or "emoji" in names) else ""
        if tag == "math":
            tex = _tex(el)
            return f"${tex}$" if tex else ""
        if tag in ("code", "kbd", "samp", "tt"):
            if el.find(".//br") is None and el.find(".//math") is None:
                link = el.find(".//a[@href]")
                code = _ticks("".join(el.itertext()))
                if link is not None and " ".join(link.text_content().split()) == code.strip("` "):
                    address = self._address(link.get("href"))
                    return f"[{code}]({address})" if address else code
                return code
            return self._text(el)
        text = self._text(el)
        if tag == "a":
            return self._link(el, text)
        if tag in ("strong", "b"):
            return _wrap(text, "**")
        if tag in ("em", "i", "cite", "dfn"):
            if "sig-param" in _classes(el) or any(up.tag == "dt" for up in el.iterancestors("dt", "p")):
                return text  # f(name=None), not f(*name=None*)
            return _wrap(text, "*")
        if tag in ("del", "s", "strike"):
            return _wrap(text, "~~")
        if tag == "sup" and re.fullmatch(r"\s*[-+−]?\w{1,4}\s*", text) and "[" not in text:
            return "^" + text.strip()
        if tag == "q":
            return f"“{text.strip()}”"
        if tag == "time" and not text.strip():
            return el.get("datetime") if re.fullmatch(r"[\dTZ:.+ -]{4,35}", el.get("datetime") or "") else ""
        if tag == "rt" and text.strip():  # how the word before it is read
            return f"（{text.strip()}）" if re.search(r"[^\x00-\u02ff]", text) else f"({text.strip()})"
        if tag == "label" and len(text) > 1 and not text[-1].isspace():
            return text + " "
        return text

    def _link(self, el, text: str) -> str:
        words = _SPACE.sub(" ", _ICONS.sub("", text).replace(_LINE, " ")).strip()
        href = el.get("href")
        if _classes(el) & SELF_LINKS and _SIGNS.match(words):
            return ""
        if not words:
            image = el.find(".//img[@alt]")
            words = " ".join(image.get("alt").split()) if image is not None and not looks_like_instruction(image.get("alt")) else ""
            if not words or href in self.named:
                return ""
        elif _MONEY_ONLY.fullmatch(words) and (image := el.find(".//img[@alt]")) is not None and not looks_like_instruction(image.get("alt")):
            words = " ".join(f"{image.get('alt')} {words}".split())  # what the price is for
        if (href or "").startswith("#") and any(up.tag in HEADINGS for up in el.iterancestors()):
            title = next(up for up in el.iterancestors() if up.tag in HEADINGS).text_content()
            if words.lower() in ("toc", "top") and title.strip() != words:
                return ""
            if 2 * len(words) > len(title.strip()):
                return text  # the title links to itself
        address = self._address(href)
        if not address or "](" in words:
            return text
        if (href or "").strip().startswith("#") and _SIGNS.match(words):
            return ""
        if (href or "").strip() in ("#", "#!") or words in (href, address):
            return text
        lead = " " if text[:1].isspace() else ""
        trail = " " if text[-1:].isspace() else ""
        return f"{lead}[{words}]({address}){trail}"

    def _line(self, text: str) -> str:
        """Running text as one paragraph."""
        lines = [_SPACE.sub(" ", line).strip() for line in _ICONS.sub("", text).replace("\xa0", " ").split(_LINE)]
        text = re.sub(r"\n{2,}", "\n\n", "\n".join(lines)).strip()
        return re.sub(r"^(?=(?:#{1,6}\s|```|~~~))", r"\\", text, flags=re.M)

    # ---- blocks ----

    def _blocks(self, el) -> list[str]:
        out: list[str] = []
        run: list[str] = [el.text or ""]

        def flush() -> None:
            text = self._line("".join(run))
            run.clear()
            if text:
                out.append(text)

        for child in el:
            if isinstance(child.tag, str) and (child.tag in BLOCKS or child in self.boxes) and child.tag not in NEVER:
                flush()
                out += self._block(child)
            else:
                piece = self._inline(child)
                if _two_links(next((part for part in reversed(run) if part), ""), piece):
                    run.append(" ")
                run.append(piece)
            run.append(child.tail or "")
        flush()
        return out

    def _block(self, el) -> list[str]:
        tag = el.tag
        if tag in HEADINGS:
            return self._heading(el)
        if tag == "pre":
            return self._code(el)
        if tag in ("ul", "ol", "menu"):
            return self._list(el)
        if tag == "table":
            return self._table(el)
        if tag == "dl":
            return self._terms(el)
        if tag == "blockquote":
            inside = "\n\n".join(self._blocks(el))
            return ["\n".join(f"> {line}".rstrip() for line in inside.split("\n"))] if inside else []
        if tag == "math":
            tex = _tex(el)
            return [f"$$\n{tex}\n$$"] if tex else []
        if tag == "summary":
            return [_wrap(text, "**") if not text.startswith("#") else text for text in self._blocks(el)]
        if tag == "a":
            return self._card(el)
        if tag in ("hr", "caption") or self._skipped(el):
            return []
        if el.get("role") == "heading" and el not in self.boxes:
            return self._heading(el, int(el.get("aria-level")) if (el.get("aria-level") or "").isdecimal() else 2)
        blocks = self._blocks(el)
        if tag in ("strong", "b") and len(blocks) == 1 and "\n" not in blocks[0] and not blocks[0].startswith(("#", "-", "|")):
            return [_wrap(blocks[0], "**")]
        return blocks

    def _heading(self, el, level: int | None = None) -> list[str]:
        level = min(max(level or int(el.tag[1]), 1), 6)
        inner = self._blocks(el) if el in self.boxes else [self._line(self._text(el))]
        text = " ".join(" ".join(inner).split())
        # A title that only leads to itself is a title, not a link.
        own = re.fullmatch(r"\[(.+)\]\((\S+)\)", text)
        if own and "](" not in own[1] and own[2].split("#")[0] == self.url.split("#")[0] and "#" in own[2]:
            text = own[1]
        text = re.sub(r"\s*[¶§#]$", "", text) if re.search(r"\w\s*[¶§]$|\s#$", text) else text
        text = text.lstrip("\\")
        if text.startswith("**") and text.endswith("**") and text.count("**") == 2:
            text = text[2:-2]
        return [f"{'#' * level} {text}"] if re.search(r"\w", text) or len(text) > 1 else []

    def _code(self, el) -> list[str]:
        whole = len(el) == 1 and el[0].tag == "code" and not (el.text or "").strip() and not (el[0].tail or "").strip()
        if not whole and len(el.findall(".//a[@href]")) > 60:  # a document set in <pre>, such as a listing of files
            text = "".join([el.text or "", *(self._inline(k) + (k.tail or "") for k in el)]).replace(_LINE, "\n")
            return ["\n".join(line.rstrip() for line in text.strip("\n").split("\n"))]
        code = _code_text(el)
        return [fenced(code, _language(el))] if code.strip() else []

    def _card(self, el) -> list[str]:
        """A link around several blocks: it goes on their title."""
        blocks = self._blocks(el)
        address = self._address(el.get("href"))
        if not address or any("](" in b for b in blocks):
            return blocks
        plain = [n for n, b in enumerate(blocks) if "\n" not in b and not b.startswith(("|", "- ", "> ", "```", "$$"))]
        at = next((n for n in plain if blocks[n].startswith("#")), plain[0] if plain else None)
        if at is not None:
            marks, _, text = blocks[at].partition(" ") if blocks[at].startswith("#") else ("", "", blocks[at])
            text = _SPACE.sub(" ", text.replace(_LINE, " ").replace("\n", " ")).strip()
            blocks[at] = f"{marks} [{text}]({address})".strip()
        return blocks

    def _list(self, el) -> list[str]:
        items = [k for k in el if isinstance(k.tag, str) and k.tag not in NEVER]
        if any(k.find(f".//{h}") is not None for k in items[:_FLAT_LIST] for h in HEADINGS[:5]):
            return [b for k in items for b in (self._block(k) if k.tag in BLOCKS or k in self.boxes else [self._line(self._inline(k))]) if b]
        start = el.get("start") or "1"
        number = int(start) if start.isdecimal() else 1
        lines = []
        for item in items:
            if item.tag in ("ul", "ol", "menu"):  # a nested list beside the items, not in one
                lines += ["  " + line for block in self._list(item) for line in block.split("\n")]
                continue
            blocks = self._blocks(item) if item.tag == "li" or item in self.boxes else [self._line(self._inline(item))]
            blocks = [b for b in blocks if b]
            if not blocks:
                continue
            tick = item.find("input[@type='checkbox']")
            if tick is None:
                tick = item.find("*/input[@type='checkbox']") if "task-list-item" in (item.get("class") or "") else None
            mark = f"{number}. " if el.tag == "ol" else "- "
            if tick is not None:
                mark += "[x] " if tick.get("checked") is not None else "[ ] "
            number += 1
            text = blocks[0]
            for block in blocks[1:]:
                text += ("\n" if re.match(r"(?:- |\d+\. )", block) else "\n\n") + block
            pad = " " * (len(mark) if tick is None else 2)
            first, *rest = text.split("\n")
            lines.append(mark + first)
            lines += [(pad + line).rstrip() for line in rest]
        return ["\n".join(lines)] if lines else []

    def _terms(self, el) -> list[str]:
        """Terms and what they mean: one line each when short, paragraphs otherwise."""
        rows, term = [], None
        for item in el.iter("dt", "dd"):
            if next((a for a in item.iterancestors("dl")), None) is not el:
                continue
            blocks = self._blocks(item)
            if item.tag == "dt":
                if term is not None and rows and rows[-1][1] is None and blocks:
                    rows[-1][0] += blocks  # two names for one thing
                    continue
                term = blocks
                rows.append([list(blocks), None])
            elif rows:
                rows[-1][1] = (rows[-1][1] or []) + blocks
            else:
                rows.append([[], blocks])
        short = all(sum(map(len, names)) < 60 and len(names) == 1 and (text or []) and len(text) == 1 and len(text[0]) < 200
                    and "\n" not in text[0] and "\n" not in names[0] for names, text in rows)
        if short and len(rows) > 1:
            return ["\n".join(f"- {names[0].rstrip(':')}: {text[0]}" for names, text in rows)]
        return [b for names, text in rows for b in [*names, *(text or [])]]

    def _table(self, el) -> list[str]:
        out = []
        caption = el.find("caption")
        if caption is not None:
            out += self._blocks(caption)
        rows = []
        for row in el.xpath("./tr | ./thead/tr | ./tbody/tr | ./tfoot/tr"):
            cells = []
            for cell in row:
                if not isinstance(cell.tag, str) or cell.tag not in ("td", "th"):
                    continue
                text = " ".join(self._blocks(cell)) if cell in self.boxes else self._line(self._text(cell))
                text = _SPACE.sub(" ", text.replace(_LINE, CELL_LINE).replace("\n", CELL_LINE))
                cells.append(re.sub(rf"(?: *{CELL_LINE} *)+", "<br>", text.strip(f" {CELL_LINE}")))
            if any(cells):
                rows.append(cells)
        if not rows:
            return out
        width = max(map(len, rows))
        lines = ["| " + " | ".join(r + [""] * (width - len(r))) + " |" for r in rows]
        lines.insert(1, "|" + " --- |" * width)
        return [*out, "\n".join(lines)]
