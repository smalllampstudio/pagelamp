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
from dataclasses import dataclass
from pathlib import Path

from .browser import cache_folder
from .scans import has_columns, is_dense, is_torn, read_scan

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

def _parse(body: bytes, **more):
    from liteparse import LiteParse

    return LiteParse(
        output_format="markdown", image_mode="off", keep_headers_footers=True, normalize_punctuation=False,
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


_LINK = re.compile(r"(?<!!)\[((?:\\.|[^\[\]\\])+)\]\((<[^<>\n]+>|[^()\s<>]+)\)")


def _whole_links(text: str) -> str:
    """A link that runs over several lines is one link: `[a](x) [b](x)` becomes `[a b](x)`."""
    out, at, before = [], 0, None
    for link in _LINK.finditer(text):
        between = text[at:link.start()]
        goes_on = between == "\n\n" and before and len(before[0]) > 40 and before[0][-1] not in ".!?:"  # taken for two paragraphs
        if before and before[1] == link[2] and (between in ("", " ", "\n") or goes_on):
            between = " " if goes_on else between
            word = before[0]
            cut = between and len(word) > 1 and word[-1] == "-" and word[-2].isalpha() and link[1][0].islower()
            before = (word[:-1] if cut else word + between) + link[1], link[2]
        else:
            out += [f"[{before[0]}]({before[1]})" if before else "", between]
            before = link[1], link[2]
        at = link.end()
    return "".join([*out, f"[{before[0]}]({before[1]})" if before else "", text[at:]])


_TABLE = re.compile(r"(?:^\|[^\n]*\n?)+|<table\b.*?</table>", re.M | re.S)


def _untorn(page) -> str:
    """The Markdown of a page. Dense columns, as in a magazine, that were taken for a table are read as columns."""
    text = page.markdown or ""
    blocks, tables = [b for b in page.blocks if "table" in b.kind], list(_TABLE.finditer(text))
    if len(blocks) != len(tables):
        return text
    parts = [[page.text_items[at] for at in block.text_item_indices] for block in blocks]
    # An old scan with the text that someone's text recognition put behind it: the sizes of its letters
    # are guesses, so lines of prose with uneven gaps were taken for tables
    guessed = "invisible-text-layer" in (page.complexity.reasons if page.complexity else ())
    false = [guessed and not has_columns(items) for items in parts]
    if all(false) and (false or guessed and is_dense(page.text_items)):
        return read_scan(page.text_items)
    for block, table, items, wrong in reversed(list(zip(blocks, tables, parts, false))):
        if wrong or is_torn(block, items, page.vector_graphics.lines if page.vector_graphics else ()):
            text = f"{text[:table.start()].rstrip()}\n\n{read_scan(items)}\n\n{text[table.end():].lstrip()}"
    return text


def read_pdf(body: bytes) -> Read:
    """The PDF as Markdown, with the headers and footers of its pages.

    LiteParse can leave them out, but it goes by lines at the edges that look alike. In a batch of
    forms or invoices these are also the answers, names and totals. A title too many is no harm."""
    try:
        found = _parse(body, ocr_enabled=False, include_complexity=True, extract_blocks=True, extract_vector_graphics=True)
    except Exception as error:
        if "password" in str(error).lower():
            raise Locked(LOCKED) from None
        text = _join(dict(enumerate(_plain(body), 1)))
        return Read(text, _title(body), "the PDF is damaged: its text was read without headings and tables" if text else None, layout=False)
    pages = {page.page_num: _whole_links(_tight(_untorn(page).strip(), page.text or "")) for page in found.pages}
    scans = [page.page_num for page in found.pages if _is_scan(page)]
    note = None
    notes = [f"only the first {len(pages):,} of {found.total_pages:,} pages were read"] if found.total_pages > len(pages) else []
    if scans:
        languages = ocr_languages()
        if languages:
            some = scans[:OCR_PAGES]
            seen = _parse(body, ocr_enabled=True, ocr_failure_fatal=False, ocr_language="+".join(languages),
                          tessdata_path=str(ocr_folder()), target_pages=",".join(map(str, some)))
            read = 0
            for page in seen.pages:
                text, before = read_scan([item for item in page.text_items if not _unreadable(item.text)]), pages[page.page_num]
                if text and (not before or _unreadable(before) or len(text.split()) > len(before.split()) + 20):
                    pages[page.page_num] = text
                    read += 1
            which = "this scan was" if len(pages) == 1 else "1 scanned page was" if read == 1 else f"{read} scanned pages were"
            if read:
                note = (f"{which} read with text recognition for {'+'.join(languages)}; expect some wrong letters. "
                        f"If it is nonsense, the language is another one (`pagelamp setup --ocr {'fra' if 'deu' in languages else 'deu'}`) or the page lies on its side")
            if len(scans) > len(some):
                notes.append(f"{len(scans) - len(some)} more scanned pages were not read")
        elif any(pages.values()):
            which = "a picture fills this page" if len(pages) == 1 else f"a picture fills {len(scans)} of the {len(pages)} pages"
            note = f"{which}. If that is a scan, its text is missing here; run `pagelamp setup --ocr` once to read it"
    return Read(_join(pages), _title(body), "; ".join(filter(None, [*notes, note])) or None, scanned=len(scans))
