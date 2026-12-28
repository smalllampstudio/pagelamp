"""PDF to Markdown: headings, paragraphs, lists and tables, page by page.

LiteParse (Apache-2.0, with its own PDFium) finds the layout. Pages that are only a picture of
text are read with Tesseract, once `pagelamp setup --ocr` has fetched the language files. pypdf
reads the few damaged files that LiteParse refuses, as plain text."""
from __future__ import annotations

import io
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .browser import cache_folder

OCR_FILES = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/{}.traineddata"
MOST_PAGES = 10_000  # LiteParse stops at 1,000 without a word
OCR_PAGES = 100  # scanned pages read at most, so that one long scan cannot take the computer for an hour
NEEDS_OCR = {"scanned", "no-text", "garbled"}  # LiteParse's own reasons; a page that has text keeps it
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
_ROMAN = re.compile(r"\b[ivxlc]+\b")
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


def _counts_pages(lines: list[tuple[int, str]]) -> bool:
    """True when the one number that changes in these lines goes up with the page: 7 on page 9, 8 on page 10."""
    columns = list(zip(*([int(n) for n in _NUMBER.findall(text)] for _, text in lines)))
    changing = [column for column in columns if len(set(column)) > 1]
    if len(changing) != 1:
        return not changing
    steps = Counter(number - page for number, (page, _) in zip(changing[0], lines))
    return steps.most_common(1)[0][1] >= .8 * len(lines)


def _dropped(page) -> list[tuple[bool, str, bool]]:
    """The lines at the edges of a page that are not in its Markdown: at the top? the text, in large letters?"""
    there = _bare(page.markdown or "")
    rows = [line.strip() for line in page.text.splitlines() if _letters(line)]
    sizes = sorted(item.font_size or 0 for item in page.text_items)
    usual = sizes[len(sizes) // 2] if sizes else 0
    large = [_letters(item.text) for item in page.text_items if (item.font_size or 0) > 1.2 * usual]
    out = []
    for at, row in enumerate(rows):
        if EDGE <= at < len(rows) - EDGE:
            continue
        parts = [part for part in re.split(r"\s{3,}", row) if not _has(there, part)]
        if any(re.search(r"[^\W\d_]{2}", part) for part in parts):  # a number alone is the page's
            text = "  ".join(parts)
            out.append((at < EDGE, text, any(len(word) > 1 and word in _letters(text) for word in large)))
    return out


def _keep_content(pages: list) -> dict[int, str]:
    """Put back what LiteParse took for a header or footer and is not: in a file of eight invoices
    the lines "Invoice 4417" and "Total due: 310.50" have the same place and words on every page."""
    out = {page.page_num: (page.markdown or "").strip() for page in pages}
    everything = _bare("\n".join(out.values()))
    groups: dict[str, list[tuple[int, str, bool, bool]]] = {}
    for page in pages:
        for top, text, large in _dropped(page):
            groups.setdefault(_ROMAN.sub("0", _NUMBER.sub("0", text)), []).append((page.page_num, text, top, large))
    back: dict[int, tuple[list[str], list[str]]] = {}
    for lines in groups.values():
        if len(lines) > 1 and _counts_pages([line[:2] for line in lines]) and not lines[0][3]:
            lines = lines[:1] if len({_letters(text) for _, text, _, _ in lines}) == 1 else []
        first: dict[str, tuple] = {}
        for line in lines:  # each text once, and only when the words are nowhere else
            first.setdefault(_letters(line[1]), line)
        lines = [line for line in first.values() if not _has(everything, line[1])]
        for number, text, top, _ in lines:
            back.setdefault(number, ([], []))[0 if top else 1].append(text)
    for number, (above, below) in back.items():
        out[number] = "\n\n".join(filter(None, [*above, out[number], *below]))
    return out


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
        pages = _keep_content(found.pages)
    scans = [page.page_num for page in found.pages if page.complexity and NEEDS_OCR.intersection(page.complexity.reasons)]
    note = None
    notes = [f"only the first {len(pages):,} of {found.total_pages:,} pages were read"] if found.total_pages > len(pages) else []
    if scans:
        languages = ocr_languages()
        if languages:
            some = scans[:OCR_PAGES]
            seen = _parse(body, furniture=furniture, ocr_enabled=True, ocr_failure_fatal=False, ocr_language="+".join(languages),
                          tessdata_path=str(ocr_folder()), target_pages=",".join(map(str, some)))
            for page in seen.pages:
                pages[page.page_num] = (page.markdown or "").strip() or pages[page.page_num]
            which = "this scan was" if len(pages) == 1 else "1 scanned page was" if len(some) == 1 else f"{len(some)} scanned pages were"
            note = f"{which} read with text recognition; expect some wrong letters"
            if len(scans) > len(some):
                note += f"; {len(scans) - len(some)} more scanned pages were not read"
        elif any(pages.values()):
            note = (f"{len(scans)} of {len(pages)} pages are scans without text and are missing here; "
                    "run `pagelamp setup --ocr` once to read them")
    return Read(_join(pages), _title(body), "; ".join(filter(None, [*notes, note])) or None, scanned=len(scans))

