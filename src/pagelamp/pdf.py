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


# ---- headers, footers and page numbers ----
#
# LiteParse leaves out lines at the top and bottom of pages that look alike. In a file of eight
# invoices these are also the numbers, dates and totals. So a page is only read without them when
# every line left out is certain to be a page number, or a title that repeats page after page.
# Every other page is read whole, and nothing is moved.

_NUMBER = re.compile(r"\d+")
_PAGE_WORD = r"(?:pages?|pg|p|seite|página|pagina|pág|pag|strana|strona|sida|side|sivu|стр|страница|trang|halaman|第|페이지|ページ|頁|页)"
_TOTAL = r"(?: ?(?:/|of|von|de|di|sur|av|из|z|共) ?\d+)"
_ROMAN = r"(?:[ivxl]{1,8}|[IVXL]{1,8})"
_PAGE = re.compile(rf"\W*(?:{_PAGE_WORD}\W{{0,3}}(?:\d+|{_ROMAN}){_TOTAL}?|\d+{_TOTAL}?\W{{0,3}}{_PAGE_WORD}(?:\W{{0,3}}共?\W?\d+\W?{_PAGE_WORD})?|\d{{1,5}}{_TOTAL}?|{_ROMAN})\W*", re.I)
_MONEY = re.compile(r"[$€£¥]|\d[.,]\d\d(?![\d.])")
_VALUE = re.compile(rf"[^\W\d_][^:：]{{1,40}}[:：](?=\s*\S)(?!//)|{_MONEY.pattern}")  # "Passed: yes", "Total 310.50"
_FEW = 3  # pages in a row on which a line has to stand
_MANY = 8  # pages that make a pattern certain where a few could be chance


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", text)


@dataclass
class _Row:
    """A line at the edge of a page that LiteParse left out, or a part of one."""
    page: int
    title: str  # without the page number
    number: str = ""  # what may be the page number
    text: str = ""
    sure: bool = False  # a title or a page number, nothing else
    first: bool = False  # where a title stands for the first time
    often: bool = False  # on so many pages that it is no question of a form


def _left_out(page) -> list[_Row]:
    rows = [line.strip() for line in page.text.splitlines() if _letters(line)]
    markdown = re.sub(r"(?<=\])\([^()\s]*\)|</?[a-z]{1,8}>", "", page.markdown or "")
    plain, there = _letters(page.text), _letters(markdown)
    numbers = Counter(_NUMBER.findall(page.text)) - Counter(_NUMBER.findall(markdown))

    def missing(row: str) -> bool:
        words = _letters(row)
        if words in there:
            return plain.count(words) > there.count(words)
        if len(words) < 16 or any(numbers[number] for number in _NUMBER.findall(row)):
            return True
        pieces = [words[n:n + 8] for n in range(0, len(words) - 7, 4)]  # a footnote sign or a hyphen may stand between
        return sum(piece in there for piece in pieces) < .5 * len(pieces)

    out = []
    for at, row in enumerate(rows):
        if (at < EDGE or at >= len(rows) - EDGE) and missing(row):
            parts = re.split(r"\s{3,}", row)
            number = next((part for part in (parts[-1], parts[0]) if _PAGE.fullmatch(part)), "")
            if not number and (m := re.search(rf"\s({_ROMAN}|\d{{1,5}})$|^({_ROMAN}|\d{{1,5}})\s", row)) and not _NUMBER.search(m[0]):
                number = m[0]
            title = " ".join((row[:-len(number)] if number and row.endswith(number) else row[len(number):] if number else row).split())
            out.append(_Row(page.page_num, title, number.strip(), row))
    return out


def _runs(pages: list[int]) -> set[int]:
    """The pages that belong to a run of at least three: every page, or every second one."""
    out: set[int] = set()
    there = set(pages)
    for page in there:
        for step in (1, 2):
            run = [page + step * n for n in range(-_FEW + 1, _FEW)]
            if any(all(p in there for p in run[at:at + _FEW]) for at in range(_FEW)):
                out.add(page)
    return out


def _judge(rows: list[_Row]) -> None:
    """Mark the rows that are page numbers or repeating titles for sure."""
    def mark(same: list[_Row]) -> None:
        for row in same:
            row.sure, row.often = True, row.often or len(same) >= _MANY
        same[0].first = True

    numbers: dict[int, set[int]] = {}
    for row in rows:
        if m := _NUMBER.search(row.number):
            numbers.setdefault(int(m[0]) - row.page, set()).add(row.page)
    counted = {far: _runs(list(pages)) for far, pages in numbers.items() if abs(far) <= 50 or len(pages) >= 20}

    def is_page(row: _Row) -> bool:
        m = _NUMBER.search(row.number)
        return not row.number or not m or row.page in counted.get(int(m[0]) - row.page, ())

    titles: dict[str, list[_Row]] = {}
    for row in rows:
        if row.title:
            titles.setdefault(row.title, []).append(row)
        elif is_page(row):
            row.sure = row.often = True
    for title, same in titles.items():
        run = _runs([row.page for row in same])
        same = [row for row in same if row.page in run]
        # "Free copies: https://..." on many pages is a title, "Passed: yes" is not
        value = _MONEY if len(run) >= _MANY and len(_letters(title)) >= 30 else _VALUE
        if same and len(_letters(title)) >= 8 and not value.search(title) and all(map(is_page, same)):
            mark(same)
    # A long title with the number of the page inside it, "L 119/12 EN Official Journal of ..."
    inside: dict[str, list[_Row]] = {}
    for row in rows:
        if len(re.findall(r"[^\W\d_]{2,}", row.text)) >= 4 and not _MONEY.search(row.text):
            for m in re.finditer(rf"(?<!\d){row.page}(?!\d)", row.text):
                inside.setdefault(" ".join(f"{row.text[:m.start()]}#{row.text[m.end():]}".split()), []).append(row)
    for same in inside.values():
        if len(same) >= _MANY:
            mark(same)


def _cut(line: str, words: str, start: bool) -> str:
    """The line without these letters at its start or its end; a header can run into a paragraph."""
    letters = _letters(line)
    if letters == words:
        return ""
    if len(words) < 8 or not (letters.startswith(words) if start else letters.endswith(words)):
        return line
    places = [n for n, sign in enumerate(line) if _letters(sign)]
    return line[places[len(words)]:] if start else line[:places[-len(words) - 1] + 1]


def _keep_content(pages: list, again) -> dict[int, str]:
    """The text of the pages. `again(numbers)` reads pages with their headers and footers."""
    out = {page.page_num: (page.markdown or "").strip() for page in pages}
    rows = [row for page in pages for row in _left_out(page)]
    _judge(rows)
    everything = _letters("\n".join(out.values()))
    whole = {row.page for row in rows if not row.sure or row.first and _letters(row.title) not in everything}
    if whole:
        drop: dict[int, set[str]] = {}
        for row in rows:
            if row.often and not row.first:
                drop.setdefault(row.page, set()).add(_letters(row.text))
        for number, text in again(sorted(whole)).items():
            lines = text.strip().splitlines()
            used = [n for n, line in enumerate(lines) if line.strip()]
            for n in {*used[:EDGE], *used[-EDGE:]}:
                for words in drop.get(number, ()):
                    if "|" not in lines[n]:
                        lines[n] = _cut(lines[n], words, start=n in used[:EDGE])
            out[number] = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return out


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
            which = "this page is" if len(pages) == 1 else f"{len(scans)} of {len(pages)} pages: each is"
            note = f"{which} mostly a picture, maybe a scan. Text in the picture is missing here; run `pagelamp setup --ocr` once to read scans"
    return Read(_join(pages), _title(body), "; ".join(filter(None, [*notes, note])) or None, scanned=len(scans))
