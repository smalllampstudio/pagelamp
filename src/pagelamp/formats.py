"""Turn files that are not HTML pages into Markdown: PDF, Word, PowerPoint, Excel, EPUB,
JSON, CSV, RSS/Atom feeds, XML, Markdown and plain text.

convert() returns None for HTML, which goes through the page extractor instead.
"""
from __future__ import annotations

import csv
import io
import json
import posixpath
import re
import zipfile
from urllib.parse import urlsplit

MAX_ROWS = 500  # per sheet or CSV file
MAX_SLIDES = 300

_EXT = {
    ".pdf": "pdf", ".docx": "docx", ".pptx": "pptx", ".xlsx": "xlsx", ".xlsm": "xlsx",
    ".epub": "epub", ".json": "json", ".csv": "csv", ".tsv": "tsv", ".md": "markdown",
    ".markdown": "markdown", ".txt": "text", ".rss": "feed", ".atom": "feed", ".xml": "xml",
    ".html": "html", ".htm": "html", ".xhtml": "html", ".ipynb": "notebook",
}
_UNSUPPORTED = {".doc": "old Word (.doc)", ".ppt": "old PowerPoint (.ppt)", ".xls": "old Excel (.xls)"}


def _root(head: bytes, declaration: bool = True) -> bytes:
    """What follows the XML declaration and any comments at the start of the file."""
    if declaration and head.startswith(b"<?xml"):
        head = head.partition(b">")[2].lstrip()
    while head.startswith(b"<!--"):
        _, closed, head = head[4:].partition(b"-->")
        if not closed:
            return b""
        head = head.lstrip()
    return head


def kind_of(body: bytes, ctype: str, url: str) -> str:
    """Best guess at what the bytes are: html, pdf, docx, ..., or 'binary'."""
    ctype = (ctype or "").split(";")[0].strip().lower()
    head = body[:2048].lstrip()
    path = urlsplit(url).path.lower()
    ext = path[path.rfind("."):] if "." in path.rsplit("/", 1)[-1] else ""
    if body[:5] == b"%PDF-" or ctype == "application/pdf":
        return "pdf"
    if body[:2] == b"PK":
        return _zip_kind(body) or "binary"
    if ext in _UNSUPPORTED:
        return "unsupported:" + _UNSUPPORTED[ext]
    if "ipynb" in ctype or ext == ".ipynb" and head[:1] == b"{":
        return "notebook"
    if ctype in ("application/json", "text/json") or ctype.endswith("+json"):
        return "json"
    if ctype in ("application/rss+xml", "application/atom+xml", "application/feed+json"):
        return "feed" if "xml" in ctype else "json"
    if ctype in ("text/csv", "application/csv"):
        return "csv"
    if ctype == "text/tab-separated-values":
        return "tsv"
    if "markdown" in ctype:
        return "markdown"
    if ctype in ("text/html", "application/xhtml+xml"):
        return "html"
    if ctype in ("application/xml", "text/xml") or ext in (".xml", ".rss", ".atom"):
        return "feed" if re.match(rb"<(rss|feed|rdf:RDF)\b", _root(head)) else "xml"
    if ctype == "text/plain" or ctype.startswith("text/"):
        return _EXT.get(ext, "text") if ext in (".md", ".markdown", ".csv", ".tsv", ".json") else "text"
    if ext in _EXT:
        return _EXT[ext]
    if re.match(rb"<(!doctype html|html|head|body)\b", _root(head, declaration=False), re.I):
        return "html"
    if head[:1] in (b"{", b"["):
        return "json"
    if not ctype and _looks_like_text(body):
        return "text"
    return "binary"


def _zip_kind(body: bytes) -> str | None:
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            names = set(z.namelist())
            if "mimetype" in names and _read_member(z, "mimetype", 200).strip() == b"application/epub+zip":
                return "epub"
            if "word/document.xml" in names:
                return "docx"
            if "ppt/presentation.xml" in names:
                return "pptx"
            if "xl/workbook.xml" in names:
                return "xlsx"
    except Exception:
        return None
    return None


MAX_UNZIPPED = 50_000_000  # all members together, counted while decompressing
MAX_MEMBER = 25_000_000
MAX_MEMBERS = 5_000


def _read_member(z: zipfile.ZipFile, name: str, limit: int) -> bytes:
    with z.open(name) as fh:
        return fh.read(limit)


def _check_zip_size(body: bytes) -> None:
    """Refuse archives that expand past the limits (zip bombs).

    The sizes in the zip headers can lie, so every member is decompressed here in
    chunks and the real bytes are counted; reading stops as soon as a limit is passed.
    """
    total = 0
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        infos = z.infolist()
        if len(infos) > MAX_MEMBERS:
            raise ValueError("the file has too many parts")
        for info in infos:
            if info.is_dir():
                continue
            member = 0
            with z.open(info) as fh:
                while chunk := fh.read(1 << 20):
                    member += len(chunk)
                    total += len(chunk)
                    if member > MAX_MEMBER:
                        raise ValueError("one part of the file expands to more than 25 MB")
                    if total > MAX_UNZIPPED:
                        raise ValueError("the file expands to more than 50 MB")


def _looks_like_text(body: bytes) -> bool:
    sample = body[:4096]
    return b"\x00" not in sample and len(sample) > 0


def decode(body: bytes, declared: str | None = None) -> str:
    """Bytes to text, with every line end as \\n: browsers read pages that way, but the parser that lxml has on Windows
    keeps the \\r."""
    return re.sub(r"\r\n?", "\n", _decode(body, declared))


def _decode(body: bytes, declared: str | None) -> str:
    """The declared charset, then a <meta charset>, then a guess."""
    for enc in (declared, _meta_charset(body)):
        if enc:
            try:
                return body.decode(enc)
            except (LookupError, UnicodeDecodeError):
                pass
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(body[:200_000]).best()
        if best is not None and best.encoding:
            return body.decode(best.encoding, "replace")
    except Exception:
        pass
    return body.decode("utf-8", "replace")


def _meta_charset(body: bytes) -> str | None:
    m = re.search(rb"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9_.:-]+)""", body[:4096], re.I)
    if not m:
        return None
    enc = m.group(1).decode("ascii", "ignore").lower()
    return {"gb2312": "gb18030", "gbk": "gb18030"}.get(enc, enc)  # gb18030 covers both


def convert(kind: str, body: bytes, text_charset: str | None = None) -> tuple[str, str]:
    """Markdown and a title for a non-HTML kind. Raises ValueError when it cannot."""
    if kind in ("docx", "pptx", "xlsx", "epub"):
        _check_zip_size(body)
    if kind == "docx":
        return _docx(body)
    if kind == "pptx":
        return _pptx(body)
    if kind == "xlsx":
        return _xlsx(body), ""
    if kind == "epub":
        return _epub(body)
    text = decode(body, text_charset)
    if kind == "json":
        return _json(text), ""
    if kind == "notebook":
        return _notebook(text)
    if kind in ("csv", "tsv"):
        return _csv(text, "\t" if kind == "tsv" else None), ""
    if kind == "feed":
        return _feed(body)
    if kind == "xml":
        fence = "`" * max(3, max((len(m) for m in re.findall(r"`+", text)), default=0) + 1)
        return f"{fence}xml\n" + text.strip() + f"\n{fence}", ""
    return text.strip(), ""


# ---- the converters ----

def table(rows: list[list[str]]) -> str:
    rows = [[re.sub(r"\s*[\r\n\v]+\s*", "<br>", _cell(c)).replace("|", "\\|") for c in r]
            for r in rows if any(str(c or "").strip() for c in r)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def _json(text: str) -> str:
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f"the JSON could not be parsed: {e}") from None
    out = json.dumps(data, indent=2, ensure_ascii=False)
    fence = "`" * max(3, max((len(m) for m in re.findall(r"`+", out)), default=0) + 1)
    return f"{fence}json\n{out}\n{fence}"


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
MAX_OUTPUT = 5_000  # characters of one output in a notebook


def _notebook(text: str) -> tuple[str, str]:
    """A Jupyter notebook: the text, the code and what the code printed. Pictures are named, not shown."""
    try:
        book = json.loads(text)
    except ValueError as e:
        raise ValueError(f"the notebook could not be parsed: {e}") from None
    cells = book.get("cells") if isinstance(book, dict) else None
    if cells is None and isinstance(book, dict) and book.get("worksheets"):  # before version 4
        cells = [c for sheet in book.get("worksheets") or [] for c in sheet.get("cells") or []]
    if not isinstance(cells, list):
        raise ValueError("it has no cells")
    about = book.get("metadata") or {}
    language = str((about.get("language_info") or {}).get("name") or (about.get("kernelspec") or {}).get("language") or "python").lower()

    def joined(value) -> str:
        return "".join(map(str, value)) if isinstance(value, list) else str(value or "")

    def block(code: str, name: str = "") -> str:
        fence = "`" * max(3, max((len(m) for m in re.findall(r"`+", code)), default=0) + 1)
        return f"{fence}{name}\n{code.rstrip()}\n{fence}"

    out = []
    for cell in cells:
        kind = cell.get("cell_type")
        source = joined(cell.get("source", cell.get("input")))
        if kind == "heading":
            source = "#" * int(cell.get("level") or 1) + " " + source
        if kind in ("markdown", "heading"):
            # A picture kept inside the notebook is a long run of letters
            out.append(re.sub(r"!\[([^\]]*)\]\((?:attachment|data):[^)]*\)", r"(picture: \1)", source).strip())
            continue
        if source.strip():
            out.append(block(source, language if kind == "code" else ""))
        for result in cell.get("outputs") or []:
            data = result.get("data") or result  # before version 4 the kinds stood beside the rest
            if result.get("output_type") in ("error", "pyerr"):
                said = joined(["\n".join(map(str, result.get("traceback") or []))]) or f"{result.get('ename')}: {result.get('evalue')}"
            elif "text/markdown" in data:
                out.append(joined(data["text/markdown"]).strip())
                continue
            else:
                said = joined(result.get("text") or data.get("text/plain") or data.get("text"))
            said = _ANSI.sub("", said).strip("\n")
            if any(k.startswith("image/") or k in ("png", "jpeg", "svg") for k in data) and not re.search(r"\n", said):
                said = f"(picture) {said}".strip()
            if len(said) > MAX_OUTPUT:
                said = said[:MAX_OUTPUT] + f"\n[{len(said) - MAX_OUTPUT} more characters of this output are left out]"
            if said.strip():
                out += ["Output:", block(said, "text")]
    text = "\n\n".join(filter(None, out))
    first = re.search(r"(?m)^#{1,2} +(.+?)\s*#*$", next((o for o in out if o.startswith("#")), ""))
    return text, str(about.get("title") or (first.group(1) if first else ""))


def _csv(text: str, delimiter: str | None) -> str:
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    rows = []
    for i, row in enumerate(csv.reader(io.StringIO(text), delimiter=delimiter)):
        if i > MAX_ROWS:
            break
        rows.append(row)
    out = table(rows)
    if len(rows) > MAX_ROWS:
        out += f"\n\n[only the first {MAX_ROWS} rows are shown]"
    return out


def _feed(body: bytes) -> tuple[str, str]:
    import lxml.etree as ET

    try:
        root = ET.fromstring(body, parser=ET.XMLParser(resolve_entities=False, no_network=True,
                                                         recover=True, huge_tree=False))
    except Exception as e:
        raise ValueError(f"the feed could not be parsed: {e}") from None

    def text_of(el, *names):
        for name in names:
            found = el.find(name)
            if found is not None:
                if found.get("href"):
                    return found.get("href")
                value = "".join(found.itertext()).strip()
                if value:
                    return value
        return ""

    atom = "{http://www.w3.org/2005/Atom}"
    channel = root.find("channel")
    if channel is not None or root.tag in ("rss", "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}RDF"):
        feed_el = channel if channel is not None else root
        title = text_of(feed_el, "title")
        items = feed_el.findall("item") or root.findall("{http://purl.org/rss/1.0/}item") or root.findall("item")
        get = lambda it: (text_of(it, "title", "{http://purl.org/rss/1.0/}title"),  # noqa: E731
                          text_of(it, "link", "{http://purl.org/rss/1.0/}link"),
                          text_of(it, "pubDate", "{http://purl.org/dc/elements/1.1/}date"),
                          text_of(it, "description", "{http://purl.org/rss/1.0/}description"))
    else:
        title = text_of(root, atom + "title")
        items = root.findall(atom + "entry")
        get = lambda it: (text_of(it, atom + "title"), _atom_link(it, atom),  # noqa: E731
                          text_of(it, atom + "updated", atom + "published"),
                          text_of(it, atom + "summary", atom + "content"))
    lines = [f"# {title}" if title else "# Feed", ""]
    for it in items[:200]:
        t, link, date, summary = get(it)
        head = f"## [{t or link}]({link})" if link else f"## {t}"
        lines.append(head)
        if date:
            lines.append(f"*{date}*")
        if summary:
            lines.append(_strip_tags(summary)[:600])
        lines.append("")
    return "\n".join(lines).strip(), title


def _atom_link(entry, atom: str) -> str:
    for link in entry.findall(atom + "link"):
        if link.get("rel") in (None, "alternate"):
            return link.get("href", "")
    return ""


def _strip_tags(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    import html as _html

    return re.sub(r"\s+", " ", _html.unescape(text)).strip()


def _docx(body: bytes) -> tuple[str, str]:
    import mammoth

    from .core import content_markdown
    from .equations import mark_equations, put_equations
    from .word_lists import mark_numbers, set_numbers

    try:
        body, equations = mark_equations(body)
    except Exception:
        equations = []  # the text without its equations is still right
    try:
        body = mark_numbers(body)
    except Exception:
        pass  # every list begins at 1
    # Pictures are not in the text, and one large one would be too much for the HTML parser.
    result = mammoth.convert_to_html(io.BytesIO(body), convert_image=lambda image: [],
                                     style_map="p[style-name='Title'] => h1:fresh")
    import lxml.html

    root = lxml.html.fragment_fromstring(result.value or "<p></p>", create_parent="div")
    set_numbers(root)
    md = put_equations(content_markdown(root), equations)
    m = re.search(r"^#\s+(.+)$", md, re.M)
    return md, m.group(1).strip() if m else ""


def _pptx(body: bytes) -> tuple[str, str]:
    with zipfile.ZipFile(io.BytesIO(body)) as pack:
        start = next((part for kind, part in _parts_of(pack, "").values() if kind == "officeDocument"), "ppt/presentation.xml")
        order, links = _xml(pack, start), _parts_of(pack, start)
        slides = [links[key][1] for el in order.iterfind("{*}sldIdLst/{*}sldId") for name, key in el.items()
                  if name.endswith("}id") and key in links]
        parts, first_title = [], ""
        for n, path in enumerate(slides, 1):
            if n > MAX_SLIDES:
                parts.append(f"[only the first {MAX_SLIDES} slides are shown]")
                break
            boxes = [box for box in _boxes(_xml(pack, path)) if _placeholder(box)[0] not in ("sldNum", "ftr", "dt")]
            head = next((box for box in boxes if _placeholder(box)[1] == "0"), None)
            title = " ".join(_box_text(head).split()) if head is not None else ""
            first_title = first_title or title
            lines = [f"## Slide {n}" + (f": {title}" if title else "")]
            for box in boxes:
                if box is head:
                    continue
                for grid in box.iterfind("{*}graphic/{*}graphicData/{*}tbl"):
                    lines.append("\n" + table([[_box_text(cell, "\n") for cell in row.iterfind("{*}tc")] for row in grid.iterfind("{*}tr")]) + "\n")
                open_levels: list[int] = []  # levels of the items this one sits under
                for para in box.iterfind("{*}txBody/{*}p"):
                    t = _para_text(para).strip()
                    if t:
                        props = para.find("{*}pPr")
                        level = int(props.get("lvl", 0)) if props is not None else 0
                        while open_levels and open_levels[-1] >= level:
                            open_levels.pop()
                        lines.append("  " * len(open_levels) + "- " + t)
                        open_levels.append(level)
            for kind, note in _parts_of(pack, path).values():
                if kind == "notesSlide" and note in pack.namelist():
                    said = "\n".join(_box_text(box) for box in _boxes(_xml(pack, note)) if _placeholder(box)[0] == "body").strip()
                    if said:
                        lines.append(f"\nNotes: {said}")
            parts.append(re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip())
    return "\n\n".join(parts), first_title


def _xml(pack: zipfile.ZipFile, path: str):
    import lxml.etree as ET

    return ET.fromstring(pack.read(path), parser=ET.XMLParser(resolve_entities=False, no_network=True, huge_tree=False))


def _parts_of(pack: zipfile.ZipFile, path: str) -> dict[str, tuple[str, str]]:
    """The parts that a part of an Office file refers to: {id: (kind, path)}."""
    folder, name = posixpath.split(path)
    listed = posixpath.join(folder, "_rels", f"{name}.rels")
    if listed not in pack.namelist():
        return {}
    return {link.get("Id"): (link.get("Type", "").rpartition("/")[2],
                             posixpath.normpath(posixpath.join("/", folder, link.get("Target", ""))).lstrip("/"))
            for link in _xml(pack, listed).iterfind("{*}Relationship") if link.get("TargetMode") != "External"}


def _boxes(slide):
    """The boxes with text and the tables of a slide, also those in groups."""
    def inside(el):
        for child in el:
            kind = child.tag.rpartition("}")[2] if isinstance(child.tag, str) else ""
            if kind in ("sp", "graphicFrame"):
                yield child
            elif kind in ("grpSp", "AlternateContent", "Choice"):  # what stands in Fallback is a picture of the same
                yield from inside(child)

    tree = slide.find("{*}cSld/{*}spTree")
    return list(inside(tree)) if tree is not None else []


def _placeholder(box) -> tuple[str, str]:
    """The kind and number of the place in the layout that a box fills; the title has number 0."""
    for part in ("nvSpPr", "nvGraphicFramePr"):
        place = box.find(f"{{*}}{part}/{{*}}nvPr/{{*}}ph")
        if place is not None:
            return place.get("type", "obj"), place.get("idx", "0")
    return "", ""


def _para_text(para, *more: str, line_break: str = " ") -> str:
    return "".join(line_break if el.tag.endswith("}br") else "".join(el.itertext("{*}t", with_tail=False))
                   for el in para.iterchildren("{*}r", "{*}br", *more))


def _box_text(box, line_break: str = " ") -> str:
    """The text of a title, a cell or a note, with what PowerPoint fills in, such as a date."""
    return "\n".join(_para_text(para, "{*}fld", line_break=line_break) for para in box.iterfind("{*}txBody/{*}p")).strip()


def _cell(v) -> str:
    """A spreadsheet value as text: dates without a midnight time, whole floats without .0."""
    import datetime as dt

    if v is None:
        return ""
    if isinstance(v, dt.datetime) and v.time() == dt.time(0):
        return v.date().isoformat()
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else format(v, ".10g")
    return str(v).strip()


def _tidy_rows(rows: list[list[str]]) -> list[list[str]]:
    """Drop empty rows and the columns that are empty in every row."""
    rows = [r for r in rows if any(c for c in r)]
    if not rows:
        return []
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    keep = [j for j in range(width) if any(r[j] for r in rows)]
    return [[r[j] for j in keep] for r in rows]


def _xlsx(body: bytes) -> str:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    parts = []
    for ws in wb.worksheets:
        rows = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i > MAX_ROWS:
                break
            rows.append([_cell(v) for v in row])
        cut = len(rows) > MAX_ROWS
        rows = _tidy_rows(rows[:MAX_ROWS])
        if not rows:
            continue
        notes = []
        while rows and sum(1 for c in rows[0] if c) == 1:  # title and note lines above the table
            notes.append(next(c for c in rows.pop(0) if c))
        rows = _tidy_rows(rows)
        body_md = "\n\n".join(notes + ([table(rows)] if rows else []))
        more = f"\n\n[only the first {MAX_ROWS} rows are shown]" if cut else ""
        parts.append(f"## {ws.title}\n\n{body_md}{more}")
    wb.close()
    return "\n\n".join(parts)


def _epub(body: bytes) -> tuple[str, str]:
    import posixpath

    import lxml.etree as ET

    from .core import content_markdown

    from urllib.parse import unquote

    parser = ET.XMLParser(resolve_entities=False, no_network=True, recover=True, huge_tree=False)
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        container = ET.fromstring(z.read("META-INF/container.xml"), parser=parser)
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None or not rootfile.get("full-path"):
            raise ValueError("the EPUB has no table of contents")
        opf_path = rootfile.get("full-path")
        opf = ET.fromstring(z.read(opf_path), parser=parser)
        base = posixpath.dirname(opf_path)
        title_el = opf.find(".//{http://purl.org/dc/elements/1.1/}title")
        title = (title_el.text or "").strip() if title_el is not None else ""
        manifest = {i.get("id"): i.get("href") for i in opf.iter("{*}item")}
        parts, total = [], 0
        for ref in opf.iter("{*}itemref"):
            href = manifest.get(ref.get("idref"))
            if not href:
                continue
            href = unquote(href.split("#", 1)[0])
            try:
                html = decode(z.read(posixpath.normpath(posixpath.join(base, href))))
            except KeyError:
                continue
            md = content_markdown(html)
            if md.strip():
                parts.append(md.strip())
                total += len(md)
            if total > 20_000_000:
                break
    return ("# " + title + "\n\n" if title else "") + "\n\n---\n\n".join(parts), title
