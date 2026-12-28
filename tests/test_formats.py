"""Every file type PageLamp reads, built in the test so nothing is downloaded."""
import io
import json
import zipfile

import pytest

from pagelamp.core import Reader, Settings, file_page
from pagelamp.formats import convert, decode, kind_of


def make_docx(text="Hello from Word") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", """<?xml version="1.0"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>""")
        z.writestr("_rels/.rels", """<?xml version="1.0"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>""")
        z.writestr("word/document.xml", f"""<?xml version="1.0"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"><w:body>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Report Title</w:t></w:r></w:p>
<w:p><w:r><w:t>{text}</w:t></w:r></w:p>
<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Cell A</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Cell B</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
</w:body></w:document>""")
    return buf.getvalue()


def make_pptx() -> bytes:
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Quarterly Plan"
    slide.placeholders[1].text_frame.text = "Ship the timer app"
    slide.notes_slide.notes_text_frame.text = "Speaker note here"
    buf = io.BytesIO()
    deck.save(buf)
    return buf.getvalue()


def make_xlsx() -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Prices"
    ws.append(["Plan", "Price"])
    ws.append(["Pro", 9.99])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_epub() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", """<?xml version="1.0"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>""")
        z.writestr("OEBPS/content.opf", """<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:title>Tiny Book</dc:title></metadata>
<manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
<spine><itemref idref="c1"/></spine></package>""")
        z.writestr("OEBPS/ch1.xhtml", "<html><body><h1>Chapter One</h1><p>It was a quiet morning. "
                   + "The timer ran down slowly. " * 20 + "</p></body></html>")
    return buf.getvalue()


RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Lamp News</title>
<item><title>First post</title><link>https://example.com/1</link><pubDate>Mon, 01 Dec 2026</pubDate>
<description>&lt;p&gt;Hello &lt;b&gt;world&lt;/b&gt;&lt;/p&gt;</description></item></channel></rss>"""
ATOM = b"""<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Atom Log</title>
<entry><title>Entry one</title><link href="https://example.com/e1"/><updated>2026-12-01</updated>
<summary>Short summary</summary></entry></feed>"""


@pytest.mark.parametrize("body, ctype, url, kind", [
    (b"%PDF-1.4 ...", "", "https://x.test/a", "pdf"),
    (make_docx(), "application/octet-stream", "https://x.test/a", "docx"),
    (make_docx(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "https://x.test/f", "docx"),
    (make_pptx(), "", "https://x.test/deck.pptx", "pptx"),
    (make_xlsx(), "", "https://x.test/s", "xlsx"),
    (make_epub(), "application/epub+zip", "https://x.test/b", "epub"),
    (b'{"a": 1}', "application/json", "https://x.test/api", "json"),
    (b'{"a": 1}', "application/vnd.api+json", "https://x.test/api", "json"),
    (b"a,b\n1,2", "text/csv", "https://x.test/d", "csv"),
    (RSS, "application/rss+xml", "https://x.test/feed", "feed"),
    (ATOM, "application/xml", "https://x.test/atom", "feed"),
    (b"<?xml version='1.0'?><config><a>1</a></config>", "text/xml", "https://x.test/c", "xml"),
    (b"# Title\n\ntext", "text/plain", "https://x.test/README.md", "markdown"),
    (b"<!doctype html><html><body>x</body></html>", "", "https://x.test/", "html"),
    (b"\x00\x01\x02binary", "application/octet-stream", "https://x.test/blob", "binary"),
    (b"old", "application/msword", "https://x.test/old.doc", "unsupported:old Word (.doc)"),
])
def test_kind_of(body, ctype, url, kind):
    assert kind_of(body, ctype, url) == kind


def test_office_files_become_markdown():
    md, title = convert("docx", make_docx())
    assert "# Report Title" in md and "Hello from Word" in md and "Cell A" in md and title == "Report Title"
    md, title = convert("pptx", make_pptx())
    assert "## Slide 1: Quarterly Plan" in md and "- Ship the timer app" in md and "Speaker note" in md
    md, _ = convert("xlsx", make_xlsx())
    assert "## Prices" in md and "| Plan | Price |" in md and "| Pro | 9.99 |" in md
    md, title = convert("epub", make_epub())
    assert title == "Tiny Book" and "Chapter One" in md and "quiet morning" in md


def test_data_files_become_markdown():
    assert '"a": 1' in convert("json", b'{"a":1}')[0]
    md = convert("csv", b"name;city\nAda;London\n")[0]
    assert "| name | city |" in md and "| Ada | London |" in md
    md, title = convert("feed", RSS)
    assert title == "Lamp News" and "## [First post](https://example.com/1)" in md and "Hello world" in md
    md, title = convert("feed", ATOM)
    assert title == "Atom Log" and "## [Entry one](https://example.com/e1)" in md


def test_feed_parser_does_not_expand_entities():
    evil = b"""<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]>
<rss><channel><title>&x;</title></channel></rss>"""
    md, _ = convert("feed", evil)
    assert "root:" not in md


def test_encodings():
    gbk = "<html><head><meta charset='gbk'></head><body>番茄工作法</body></html>".encode("gbk")
    assert "番茄工作法" in decode(gbk)
    assert "番茄工作法" in decode("番茄工作法".encode("gb18030"), "gb2312")
    assert decode("café".encode("latin-1"), "iso-8859-1") == "café"


async def test_line_ends_of_windows():
    """The parser that lxml has on Windows keeps the \\r, and a page with them read worse there than on a Mac."""
    assert decode(b"one\r\ntwo\rthree\n") == "one\ntwo\nthree\n"
    page = "<h1>Lamps</h1>\n<p>A lamp\n on a desk.</p>\n<pre>\na = 1\n\nb = 2\n</pre>\n"
    async with Reader(Settings()) as reader:
        for name, text in (("/a.html", page), ("/a.md", "# Lamps\n\n- one\n- two\n"), ("/a.txt", "one\ntwo\n")):
            as_is, windows = [(await reader.read_bytes(body, name)).markdown for body in (text.encode(), text.replace("\n", "\r\n").encode())]
            assert as_is and windows == as_is


def test_unsupported_and_binary_pages_say_so():
    page = file_page("https://x.test/old.doc", b"old", "unsupported:old Word (.doc)")
    assert not page.ok and "not supported" in page.error
    page = file_page("https://x.test/blob", b"\x00", "binary")
    assert not page.ok


async def test_end_to_end_docx_and_gbk(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        doc = await r.read(f"{site}/report.docx")
        gbk = await r.read(f"{site}/gbk")
        feed = await r.read(f"{site}/feed")
    assert doc.ok and doc.mode == "docx" and "Hello from Word" in doc.markdown
    assert gbk.ok and "番茄工作法" in gbk.markdown
    assert feed.ok and feed.mode == "feed" and "First post" in feed.markdown


def test_zip_bomb_is_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"0" * 60_000_000)
    with pytest.raises(ValueError):
        convert("docx", buf.getvalue())


def test_zip_bomb_with_lying_headers_is_refused():
    import struct
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"0" * 60_000_000)
    data = bytearray(buf.getvalue())
    # Claim the member is 100 bytes, in both the local and the central header.
    for sig, off in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        i = data.find(sig)
        struct.pack_into("<I", data, i + off, 100)
    with pytest.raises(Exception):
        convert("docx", bytes(data))


def test_huge_mimetype_member_is_not_read_whole():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", b"0" * 60_000_000)
    assert kind_of(buf.getvalue(), "", "https://x.test/b") == "binary"


def test_office_xml_entities_are_not_read_from_disk():
    d = make_docx("X")
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(d)) as src, zipfile.ZipFile(buf, "w") as dst:
        for i in src.infolist():
            data = src.read(i)
            if i.filename == "word/document.xml":
                data = data.replace(b'<?xml version="1.0"?>', b'<?xml version="1.0"?><!DOCTYPE w:document '
                                    b'[<!ENTITY x SYSTEM "file:///etc/passwd">]>').replace(b">X<", b">&x;<")
            dst.writestr(i, data)
    try:
        md, _ = convert("docx", buf.getvalue())
    except Exception:
        return
    assert "root:" not in md


def test_fences_survive_backticks():
    md = convert("json", b'{"a": "```"}')[0]
    assert md.startswith("````json") and md.endswith("````")


def test_spreadsheet_drops_empty_columns_and_keeps_notes_above_the_table():
    import io

    import openpyxl

    from pagelamp.formats import _xlsx

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws["A1"] = "Weekly prices"
    ws["A2"] = "Prices in pence per litre."
    ws.append([])
    ws.append(["Date", None, "Price", None])
    import datetime as dt
    ws.append([dt.datetime(2026, 12, 14), None, 150.60196900000003, None])
    ws["H20"] = None
    buf = io.BytesIO()
    wb.save(buf)
    md = _xlsx(buf.getvalue())
    assert "Weekly prices\n\nPrices in pence per litre." in md
    assert "| Date | Price |" in md
    assert "| 2026-12-14 | 150.601969 |" in md


def test_slide_bullets_do_not_skip_levels():
    import io

    from pptx import Presentation

    from pagelamp.formats import _pptx

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Plan"
    frame = slide.placeholders[1].text_frame
    frame.text = "the action plan"
    for word in ("prevention", "detection"):
        p = frame.add_paragraph()
        p.text = word
        p.level = 3
    buf = io.BytesIO()
    deck.save(buf)
    md, _ = _pptx(buf.getvalue())
    assert "- the action plan\n  - prevention\n  - detection" in md


def test_file_type_check_is_quick_on_hostile_comments():
    """A crafted run of comment markers must not make the type check hang."""
    import time

    from pagelamp.formats import kind_of
    body = b"<!--" + b"--><!--" * 280
    start = time.perf_counter()
    assert kind_of(body, "application/xml", "https://a.test/x") == "xml"
    kind_of(body, "", "https://a.test/x")
    assert time.perf_counter() - start < 1


def test_comments_before_the_root_element_are_skipped():
    from pagelamp.formats import kind_of
    notes = b"<!-- one -->\n<!-- two\n - lines -->\n"
    assert kind_of(b'<?xml version="1.0"?>' + notes + b"<rss></rss>", "text/xml", "https://a.test/x") == "feed"
    assert kind_of(notes + b"<html></html>", "", "https://a.test/x") == "html"


def run(text):
    return f"<m:r><m:t>{text}</m:t></m:r>"


ROOT = (f"<m:oMath>{run('x=')}<m:f><m:num>{run('-b±')}<m:rad><m:radPr><m:degHide m:val='1'/></m:radPr><m:deg/><m:e><m:sSup>"
        f"<m:e>{run('b')}</m:e><m:sup>{run('2')}</m:sup></m:sSup>{run('-4ac')}</m:e></m:rad></m:num><m:den>{run('2a')}</m:den></m:f></m:oMath>")
SUM = (f"<m:oMath><m:nary><m:naryPr><m:chr m:val='∑'/></m:naryPr><m:sub>{run('i=1')}</m:sub><m:sup>{run('n')}</m:sup>"
       f"<m:e><m:sSub><m:e>{run('x')}</m:e><m:sub>{run('i')}</m:sub></m:sSub></m:e></m:nary></m:oMath>")


def test_word_equations_become_latex():
    md, _ = convert("docx", make_docx(f"The sum </w:t></w:r>{SUM}<w:r><w:t> is even.</w:t></w:r></w:p><w:p><m:oMathPara>{ROOT}</m:oMathPara><w:r><w:t>"))
    flat = md.replace(" ", "")
    assert r"Thesum$\sum_{i=1}^{n}x_{i}$iseven." in flat, md
    assert r"$$x=\frac{-b\pm\sqrt{b^{2}-4ac}}{2a}$$" in flat, md


def test_word_equation_in_a_table_keeps_its_row():
    size = "<m:oMath><m:d><m:dPr><m:begChr m:val='|'/><m:endChr m:val='|'/></m:dPr><m:e>" + run("a") + "</m:e></m:d></m:oMath>"
    row = "<w:tr><w:tc><w:p>{}</w:p></w:tc><w:tc><w:p><w:r><w:t>end</w:t></w:r></w:p></w:tc></w:tr>"
    md, _ = convert("docx", make_docx("T</w:t></w:r></w:p><w:tbl>" + row.format("<w:r><w:t>K</w:t></w:r>") + row.format(size)
                                      + "</w:tbl><w:p><w:r><w:t>after"))
    line = next(x for x in md.splitlines() if "vert" in x)
    assert line.count("|") == 3 and line.endswith("| end |") and "$" in line


def test_a_broken_equation_leaves_the_text():
    md, _ = convert("docx", make_docx("Before</w:t></w:r><m:oMath><m:f/></m:oMath><w:r><w:t> after"))
    assert "Before" in md and "after" in md and not [c for c in md if ord(c) >= 0x100000]
