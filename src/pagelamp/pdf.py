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


# ---- headers, footers and page numbers ----
#
# LiteParse leaves out lines at the top and bottom of pages that look alike. In a file of eight
# invoices these are also the numbers, dates and totals, in a batch of letters the first sentence.
# So a page is only read without them when every line left out is a header, a footer or a page
# number beyond doubt. Every other page is read whole: a title too many is no harm.

_NUMBER = re.compile(r"\d+")
_PAGE_WORD = r"(?:pages?|pg|p|seite|página|pagina|pág|pag|strana|strona|sida|side|sivu|стр|страница|trang|halaman|第|페이지|ページ|頁|页)"
_TOTAL = r"(?: ?(?:/|of|von|de|di|sur|av|из|z|共) ?\d+)"
_ROMAN = r"(?:[ivxl]{1,8}|[IVXL]{1,8})"
_PAGE = re.compile(rf"\W*(?:{_PAGE_WORD}\W{{0,3}}(?:\d+|{_ROMAN}){_TOTAL}?|\d+{_TOTAL}?\W{{0,3}}{_PAGE_WORD}(?:\W{{0,3}}共?\W?\d+\W?{_PAGE_WORD})?|\d{{1,5}}{_TOTAL}?|{_ROMAN})\W*", re.I)
_VALUE = re.compile(r"[^\W\d_][^:：]{1,40}[:：](?=\s*\S)(?!//)|[$€£¥]|\d[.,]\d\d(?![\d.])")  # "Passed: yes", "Total 310.50"
_MANY = 8  # pages on which a header stands, with at most three pages between two of them
_LONG = 30  # pages of a file in which the count may start later than the file


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", text)


@dataclass
class _Row:
    """One line of a page, over all its columns."""
    page: int
    y: float
    height: float
    parts: list[str]  # what a wide space separates
    text: str = ""
    apart: bool = False  # at the very top or bottom, with a gap to the text
    bottom: bool = False
    large: bool = False


def _rows(page) -> list[_Row]:
    rows: list[list] = []
    for item in sorted((item for item in page.text_items if item.text.strip()), key=lambda item: item.y + item.height):
        low = item.y + item.height
        if rows and low - rows[-1][0] < .5 * item.height:
            rows[-1][1].append(item)
        else:
            rows.append([low, [item]])
    out = []
    for low, items in rows:
        if not _letters("".join(item.text for item in items)):
            continue  # a drawn line; a tick or a minus beside words is kept, it may be the answer
        items.sort(key=lambda item: item.x)
        parts, end = [], None
        for item in items:
            if end is None or item.x - end > 1.5 * item.height:
                parts.append(item.text.strip())
            else:
                parts[-1] += " " * (item.x - end > .1 * item.height) + item.text.strip()
            end = item.x + item.width
        out.append(_Row(page.page_num, low, max(item.height for item in items), parts, " ".join(parts)))
    if len(out) > 3:
        steps = [below.y - above.y for above, below in zip(out, out[1:])]
        usual = max(1.4 * sorted(steps)[len(steps) // 2], 1.8 * sorted(row.height for row in out)[len(out) // 2])
        for bottom, edge, gaps in ((False, out[:2], steps[:2]), (True, out[:-3:-1], steps[:-3:-1])):  # a header has one line or two
            far = next((n for n in (1, 0) if gaps[n] > usual), -1)
            for n, row in enumerate(edge):
                row.apart, row.bottom = n <= far, bottom
    return out


def _left_out(page, rows: list[_Row]) -> list[_Row]:
    markdown = re.sub(r"(?<=\])\([^()\s]*\)|</?[a-z]{1,8}>", "", page.markdown or "")
    plain, there = "".join(_letters(row.text) for row in rows), _letters(markdown)
    numbers = Counter(_NUMBER.findall(" ".join(row.text for row in rows))) - Counter(_NUMBER.findall(markdown))

    def missing(row: _Row) -> bool:
        words = _letters(row.text)
        if words in there:
            return plain.count(words) > there.count(words)
        if len(words) < 16 or any(numbers[number] for number in _NUMBER.findall(row.text)):
            return True
        pieces = [words[n:n + 8] for n in range(0, len(words) - 7, 4)]  # a footnote sign or a hyphen may stand between
        return sum(piece in there for piece in pieces) < .5 * len(pieces)

    return [row for row in rows if missing(row)]


def _title_of(row: _Row, count: int) -> str | None:
    """The row without its page number; None if a number in that place is not the page's own. Numbers that
    only count up with the pages may be tickets or rooms. In a long file the count may start after a preface."""
    at = next((n for n in (len(row.parts) - 1, 0) if _PAGE.fullmatch(row.parts[n])), None)
    if at is None:
        return row.text
    title, number = " ".join(part for n, part in enumerate(row.parts) if n != at), _NUMBER.search(row.parts[at])
    far = int(number[0]) - row.page if number else 0
    return title if not far or not title and row.bottom and count >= _LONG and abs(far) <= _LONG else None


def _headers(rows: dict[int, list[_Row]], lost: list[_Row]) -> set[int]:
    """The ids of the lines left out that are headers, footers or page numbers beyond doubt."""
    kinds: dict[tuple, list[_Row]] = {}
    for row in lost:
        title = _title_of(row, len(rows))
        if title is not None and not row.large and (not title or len(_letters(title)) >= 8 and not _VALUE.search(title)):
            kinds.setdefault((title, row.bottom), []).append(row)
    sure: set[int] = set()
    for (title, _), same in kinds.items():
        usual = sorted(row.y for row in same)[len(same) // 2]
        chain: list[_Row] = []
        for row in [row for row in same if abs(row.y - usual) < 6] + [None]:
            if chain and (row is None or row.page - chain[-1].page > 4):
                pages = {one.page for one in chain}
                step = 2 if len({page % 2 for page in pages}) == 1 else 1  # left and right pages have their own titles
                other = title and any(abs(one.y - usual) < 6 and _title_of(one, len(rows)) != title  # "passed" here, "failed" there
                                      for page in range(min(pages), max(pages), step) for one in rows.get(page, ()))
                if len(pages) >= _MANY and sum(one.apart for one in chain) > .6 * len(chain) and not other:
                    sure.update(id(one) for one in chain[bool(title):])  # the first one stays, to be read once
                chain = []
            chain.append(row)
    return sure


def _keep_content(pages: list, again) -> dict[int, str]:
    """The text of the pages. `again(numbers)` reads pages with their headers and footers."""
    out = {page.page_num: (page.markdown or "").strip() for page in pages}
    rows = {page.page_num: _rows(page) for page in pages}
    lost = []
    for page in pages:
        sizes = sorted(row.height for row in rows[page.page_num])
        for row in _left_out(page, rows[page.page_num]):
            row.large = row.height > 1.15 * sizes[len(sizes) // 2]  # a heading
            lost.append(row)
    sure = _headers(rows, lost)
    whole = {row.page for row in lost if id(row) not in sure}
    return out | ({number: text.strip() for number, text in again(sorted(whole)).items()} if whole else {})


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
    # A scan with a stamp, the name of an app or a signature on it, or a picture with some words
    large = found.full_page_image or (found.largest_image_coverage or 0) > .6
    return bool("sparse-text" in reasons and large and (found.text_length or 0) < 400)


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
    if not furniture:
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
                if text and (not before or _unreadable(before) or len(text.split()) > len(before.split()) + 20):
                    pages[page.page_num] = _tight(text, page.text or "")
                    read += 1
            which = "this scan was" if len(pages) == 1 else "1 scanned page was" if read == 1 else f"{read} scanned pages were"
            if read:
                note = (f"{which} read with text recognition for {'+'.join(languages)}; expect some wrong letters. "
                        "If it is nonsense, the language is another one (`pagelamp setup --ocr deu`) or the page lies on its side")
            if len(scans) > len(some):
                notes.append(f"{len(scans) - len(some)} more scanned pages were not read")
        elif any(pages.values()):
            which = "a picture fills this page" if len(pages) == 1 else f"a picture fills {len(scans)} of the {len(pages)} pages"
            note = f"{which}. If that is a scan, its text is missing here; run `pagelamp setup --ocr` once to read it"
    return Read(_join(pages), _title(body), "; ".join(filter(None, [*notes, note])) or None, scanned=len(scans))
