"""PDF to Markdown: headings, paragraphs, lists and tables, page by page.

LiteParse (Apache-2.0, with its own PDFium) finds the layout. Pages that are only a picture of
text are read with Tesseract, once `pagelamp setup --ocr` has fetched the language files. pypdf
reads the few damaged files that LiteParse refuses, as plain text."""
from __future__ import annotations

import io
import os
import re
import tempfile
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

from .browser import cache_folder

OCR_FILES = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/{}.traineddata"
MOST_PAGES = 10_000  # LiteParse stops at 1,000 without a word
OCR_PAGES = 100  # scanned pages read at most, so that one long scan cannot take the computer for an hour
LANGUAGE = re.compile(r"[a-z]{3}(?:_[a-z]{3,5}){0,2}")

EDGE = 4  # lines at the top and at the bottom of a page where headers and footers are

LOCKED = "the PDF is locked with a password"
SCANNED = "the PDF is a scan without text; run `pagelamp setup --ocr` once to read scanned pages"


class Locked(Exception):
    """The PDF needs a password."""


@dataclass
class Read:
    text: str
    title: str = ""
    note: str | None = None
    layout: bool = True  # False: plain text, where a "# line" is not a heading
    scanned: int = 0  # pages that have no text of their own


# ---- the language files for scanned pages ----

def ocr_folder() -> Path:
    return cache_folder() / "tessdata"


def ocr_languages() -> list[str]:
    return sorted(p.stem for p in ocr_folder().glob("*.traineddata") if LANGUAGE.fullmatch(p.stem))


def download_ocr(language: str) -> Path:
    """Fetch the file of one language, such as eng, deu or chi_sim (1 to 15 MB)."""
    import httpx

    if not LANGUAGE.fullmatch(language):
        raise ValueError(f"{language!r} is not a language code; use codes such as eng, deu, fra or chi_sim")
    folder = ocr_folder()
    folder.mkdir(parents=True, exist_ok=True)
    handle, part = tempfile.mkstemp(prefix="download-", dir=folder)
    try:
        with os.fdopen(handle, "wb") as out, \
                httpx.stream("GET", OCR_FILES.format(language), follow_redirects=True, timeout=60) as answer:
            if answer.status_code == 404:
                raise ValueError(f"there is no text recognition file for {language!r}; use codes such as eng, deu, fra or chi_sim")
            answer.raise_for_status()
            for chunk in answer.iter_bytes(1 << 20):
                out.write(chunk)
        target = folder / f"{language}.traineddata"
        os.replace(part, target)
        return target
    finally:
        Path(part).unlink(missing_ok=True)


# ---- reading ----

def _parse(body: bytes, *, furniture: bool, **more):
    from liteparse import LiteParse

    return LiteParse(
        output_format="markdown", image_mode="off", keep_headers_footers=furniture, normalize_punctuation=False,
        max_pages=MOST_PAGES, ocr_backend="tesseract", num_workers=max(1, min(4, (os.cpu_count() or 2) - 1)), quiet=True, **more,
    ).parse(body)


def _title(body: bytes) -> str:
    from pypdf import PdfReader

    try:
        return str((PdfReader(io.BytesIO(body)).metadata or {}).get("/Title") or "").strip()
    except Exception:
        return ""


def _plain(body: bytes) -> list[str]:
    from pypdf import PdfReader

    return [(page.extract_text() or "").strip() for page in PdfReader(io.BytesIO(body)).pages]


def _join(pages: dict[int, str]) -> str:
    return "\n\n".join(f"<!-- page {n} -->\n\n{text}" for n, text in sorted(pages.items()) if text)


_NUMBER = re.compile(r"\d+")
_ROMAN = re.compile(r"^[ivxlc]+\s+(?=\S)|(?<=\S)\s+[ivxlc]+$")
_LABEL = re.compile(r"[^\W\d_][^:：]{1,40}[:：](?=\s*\S)(?!//)")
_FIELD = re.compile(rf"^{_LABEL.pattern}|[$€£¥]|\d[.,]\d\d(?![\d.])")  # "Passed: yes", "Total 310.50"
_PAGE_WORD = r"(?:pages?|pg|p|seite|página|pagina|pág|pag|strana|strona|sida|side|sivu|стр|страница|trang|halaman|第|페이지|ページ|頁|页)"
_TOTAL = r"(?: ?(?:/|of|von|de|di|sur|av|из|z) ?\d+)"
_PAGE = re.compile(rf"\W*(?:{_PAGE_WORD}\W{{0,3}}\d+{_TOTAL}?|\d+{_TOTAL}?\W{{0,3}}{_PAGE_WORD}|\d+{_TOTAL}?)\W*", re.I)
_MARKUP = re.compile(r"(?<=\])\((?:[^()\s]|\([^()\s]{0,200}\)){0,2000}\)|</?[a-z]{1,8}>")
_DROP_SIGNS = re.compile(r"[\W_]+")


def _letters(text: str) -> str:
    return _DROP_SIGNS.sub("", text)


def _bare(markdown: str) -> str:
    """The letters of a Markdown text without link addresses and tags."""
    return _letters(_MARKUP.sub("", markdown))


def _has(letters: str, words: str) -> bool:
    """True when most of the words are there; a footnote sign or a hyphen may stand between them."""
    words = _letters(words)
    if words in letters or len(words) < 16:
        return words in letters
    pieces = [words[n:n + 8] for n in range(0, len(words) - 7, 4)]
    return sum(piece in letters for piece in pieces) >= .5 * len(pieces)


@dataclass
class _Line:
    """A line at the edge of a page that LiteParse left out."""
    page: int
    top: bool
    parts: list[str]  # what a wide space separates
    large: bool = False  # in larger type than the text of the page
    text: str = ""

    def __post_init__(self):
        self.text = "  ".join(self.parts)


def _left_out(page) -> list[_Line]:
    there = _bare(page.markdown or "")
    rows = [line.strip() for line in page.text.splitlines() if _letters(line)]
    sizes = sorted(item.font_size or 0 for item in page.text_items)
    usual = sizes[len(sizes) // 2] if sizes else 0
    large = {_letters(item.text) for item in page.text_items if (item.font_size or 0) > 1.2 * usual} - {""}
    out = []
    for at, row in enumerate(rows):
        if at < EDGE or at >= len(rows) - EDGE:
            parts = [part for part in re.split(r"\s{3,}", row) if not _has(there, part)]
            if parts:
                out.append(_Line(page.page_num, at < EDGE, parts, any(words in _letters(row) for words in large)))
    return out


def _without_page_number(lines: list[_Line]) -> list[_Line]:
    """The same lines without the part that is the number of the page. Only what is certain goes: a
    number that stands alone and is close to the count of the pages, one next to a word for "page",
    or in a long line exactly the count, which the page marks show too. "Invoice 1001", then
    "Invoice 1002" on the next page and so on stays."""
    out = []
    for n, part in enumerate(lines[0].parts):
        same = [line.parts[n] for line in lines if len(line.parts) > n]
        far = Counter(int(m[0]) - line.page for line, text in zip(lines, same) if (m := _NUMBER.search(text)) and len(m[0]) < 6)
        steps, often = far.most_common(1)[0] if far else (0, 0)
        counts = often >= .8 * len(same) and (len(set(same)) > 1 or len(lines) == 1)
        if counts and _PAGE.fullmatch(part) and (abs(steps) <= 50 or re.search(r"[^\W\d]", part)):
            continue
        out.append(n)
    number = _page_column(lines) if len(out) == len(lines[0].parts) else None
    if number is not None and not lines[0].large and len(re.findall(r"[^\W\d_]{2,}", lines[0].text)) >= 4:
        found = [list(_NUMBER.finditer(line.text))[number] for line in lines]
        return [replace(line, parts=[(line.text[:m.start()] + line.text[m.end():]).strip()]) for line, m in zip(lines, found)]
    return [replace(line, parts=[part for n, part in enumerate(line.parts) if n in out or n >= len(lines[0].parts)]) for line in lines]


def _page_column(lines: list[_Line]) -> int | None:
    """Which number of these lines is the page, when nothing else changes in them."""
    changing = [(n, column) for n, column in enumerate(zip(*(_NUMBER.findall(line.text) for line in lines))) if len(set(column)) > 1]
    if len(lines) > 2 and len(changing) == 1 and all(int(number) == line.page for number, line in zip(changing[0][1], lines)):
        return changing[0][0]
    return None


def _keep_content(pages: list, again) -> dict[int, str]:
    """Put back what LiteParse took for a header or footer and is not: in a file of eight invoices
    the lines "Invoice 4417" and "Total due: 310.50" have the same place and words on every page.
    A title that repeats is kept once. `again(numbers)` reads pages with their headers and footers."""
    out = {page.page_num: (page.markdown or "").strip() for page in pages}
    everything = _bare("\n".join(out.values()))
    groups: dict[str, list[_Line]] = {}
    for page in pages:
        for line in _left_out(page):
            label = _LABEL.match(line.text)  # the lines "Passed: yes" and "Passed: no" belong together
            groups.setdefault(label[0] if label else _NUMBER.sub("0", _ROMAN.sub("", line.text)), []).append(line)
    once: dict[int, list[_Line]] = {}
    drop: dict[int, set[str]] = {}
    whole: dict[int, list[_Line]] = {}  # pages with content among the lines that were left out
    for lines in groups.values():
        short = _without_page_number(lines)
        for line in lines:
            drop.setdefault(line.page, set()).add(_letters(line.text))
        kept = [line for line in short if re.search(r"[^\W\d_]{2}", line.text)]
        if not kept:
            continue
        titles = {_letters(_ROMAN.sub("", line.text)) for line in kept}
        if len(titles) > 1 or len(lines) > 1 and _FIELD.search(kept[0].text):
            for line in kept:
                whole.setdefault(line.page, []).append(line)
                drop[line.page].discard(_letters(line.text))
        elif not _has(everything, _ROMAN.sub("", kept[0].text)):
            once.setdefault(kept[0].page, []).append(replace(kept[0], large=False))
    for number, text in (again(sorted(whole)) if whole else {}).items():
        text = _less(text, out[number], drop[number])
        if {_letters(line) for line in out[number].splitlines()} <= {_letters(line) for line in text.splitlines()}:
            out[number] = text
        else:  # a header that ran into a paragraph: the lines are put above and below instead
            once.setdefault(number, []).extend(whole[number])
    for number, lines in once.items():
        lines = [line for line in lines if not _has(_bare(out[number]), line.text)]
        out[number] = "\n\n".join(filter(None, [*("# " * line.large + line.text for line in lines if line.top), out[number], *(line.text for line in lines if not line.top)]))
    return out


def _less(text: str, clean: str, drop: set[str]) -> str:
    """A page with its headers and footers, without those that are only a title or the page number."""
    known = {_letters(line) for line in clean.splitlines()}
    lines = text.strip().splitlines()
    used = [n for n, line in enumerate(lines) if line.strip()]
    for n in {*used[:EDGE], *used[-EDGE:]}:
        words = _letters(lines[n])
        if words not in known and (words in drop or _PAGE.fullmatch(lines[n].strip(" #*_"))):
            lines[n] = ""
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ---- scans ----

def _unreadable(text: str) -> bool:
    """A font without a table of its letters gives signs that mean nothing."""
    signs = [c for c in text if not c.isspace()]
    return sum(c == "\ufffd" or unicodedata.category(c) in ("Cc", "Co", "Cn") for c in signs) > .1 * len(signs)


def _is_scan(page) -> bool:
    """A page whose text is only in its picture. Text that can be read is never replaced."""
    if not (found := page.complexity):
        return False
    reasons, words = set(found.reasons), len((page.text or "").split())
    if "garbled" in reasons and _unreadable(page.text or ""):
        return True
    if words < 12 and reasons & {"scanned", "no-text"}:  # not an empty page
        return bool((found.image_coverage or 0) > .02 or found.full_page_image or reasons & {"scanned", "vector-text"})
    # A stamp, or the name of the scanning app, on the edge of a scanned page
    edge = .12 * page.height
    return bool("sparse-text" in reasons and found.full_page_image and (found.text_length or 0) < 200
                and all(item.y + item.height < edge or item.y > page.height - edge for item in page.text_items if item.text.strip()))


_EAST = r"[\u3001-\u303f\u3041-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff01-\uff60]"  # Chinese and Japanese: no space between words
_JOINT = re.compile(rf"(?<=({_EAST})) (?=({_EAST}))")


def _tight(text: str, plain: str) -> str:
    """Lines of Chinese or Japanese are joined without a space; one that the page itself has stays."""
    if not _JOINT.search(text):
        return text
    spaced = set(re.findall(rf"({_EAST})[ \u3000]+(?=({_EAST}))", plain))
    return _JOINT.sub(lambda m: " " if (m[1], m[2]) in spaced else "", text)


def read_pdf(body: bytes, furniture: bool = False) -> Read:
    """The PDF as Markdown. `furniture` keeps headers and footers that repeat on every page."""
    try:
        found = _parse(body, furniture=furniture, ocr_enabled=False, include_complexity=True)
    except Exception as error:
        if "password" in str(error).lower():
            raise Locked(LOCKED) from None
        text = _join(dict(enumerate(_plain(body), 1)))
        return Read(text, _title(body), "the PDF is damaged: its text was read without headings and tables" if text else None, layout=False)
    pages = {page.page_num: (page.markdown or "").strip() for page in found.pages}
    if not furniture and len(pages) > 1:
        def again(numbers: list[int]) -> dict[int, str]:
            seen = _parse(body, furniture=True, ocr_enabled=False, target_pages=",".join(map(str, numbers)))
            return {page.page_num: page.markdown or "" for page in seen.pages}
        pages = _keep_content(found.pages, again)
    pages = {page.page_num: _tight(pages[page.page_num], page.text or "") for page in found.pages}
    scans = [page.page_num for page in found.pages if _is_scan(page)]
    note = None
    notes = [f"only the first {len(pages):,} of {found.total_pages:,} pages were read"] if found.total_pages > len(pages) else []
    if scans:
        languages = ocr_languages()
        if languages:
            some = scans[:OCR_PAGES]
            seen = _parse(body, furniture=True, ocr_enabled=True, ocr_failure_fatal=False, ocr_language="+".join(languages),
                          tessdata_path=str(ocr_folder()), target_pages=",".join(map(str, some)))
            read = 0
            for page in seen.pages:
                text, before = (page.markdown or "").strip(), pages[page.page_num]
                if text and (_unreadable(before) or len(text.split()) > len(before.split()) + 5 or not before):
                    pages[page.page_num] = _tight(text, page.text or "")
                    read += 1
            which = "this scan was" if len(pages) == 1 else "1 scanned page was" if read == 1 else f"{read} scanned pages were"
            if read:
                note = (f"{which} read with text recognition for {'+'.join(languages)}; expect some wrong letters. "
                        "If it is nonsense, the language is another one (`pagelamp setup --ocr deu`) or the page lies on its side")
            if len(scans) > len(some):
                notes.append(f"{len(scans) - len(some)} more scanned pages were not read")
        elif any(pages.values()):
            which = "this page looks like a scan; its text is" if len(pages) == 1 else \
                f"{len(scans)} of {len(pages)} pages look like scans; their text is"
            note = f"{which} missing here. Run `pagelamp setup --ocr` once to read scans"
    return Read(_join(pages), _title(body), "; ".join(filter(None, [*notes, note])) or None, scanned=len(scans))
