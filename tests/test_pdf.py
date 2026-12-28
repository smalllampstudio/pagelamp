"""PDFs: headings, paragraphs, tables, scans, and files that cannot be read."""
import asyncio
import io

import pytest

from pagelamp import Reader, Settings
from pagelamp import pdf as P
from pagelamp.cli import _files_of, main


def make_pdf(*pages, title="") -> bytes:
    """A PDF from pages of (x, y, size, text) and (x1, y1, x2, y2) lines; sizes of 14 and more are bold."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
               b"<< /Title (" + title.encode() + b") >>"]
    kids = []
    for page in pages:
        draw = []
        for item in page:
            if isinstance(item[3], str):
                x, y, size, text = item
                text = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
                draw.append(f"BT /{'B' if size >= 14 else 'F'} {size} Tf {x} {y} Td ({text}) Tj ET")
            else:
                draw.append("{} {} m {} {} l S".format(*item))
        stream = "\n".join(draw).encode("latin-1")
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                       b"/Resources << /Font << /F 3 0 R /B 4 0 R >> >> >>" % len(objects))
        kids.append(b"%d 0 R" % len(objects))
    objects[1] = b"<< /Type /Pages /Kids [" + b" ".join(kids) + b"] /Count %d >>" % len(kids)
    out, places = bytearray(b"%PDF-1.4\n"), []
    for n, body in enumerate(objects, 1):
        places.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % at for at in places)
    out += b"trailer\n<< /Size %d /Root 1 0 R /Info 5 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, start)
    return bytes(out)


WORDS = ("The lamp shop repaired forty lanterns in the spring and sold",
         "most of them to harbour towns along the northern coast, where",
         "the winter evenings are long and a steady light is welcome.")


def body(y, lines=WORDS):
    return [(72, y - 14 * n, 11, line) for n, line in enumerate(lines)]


REPORT = [(72, 720, 24, "Annual lamp report"), *body(680), (72, 620, 16, "Repairs by season"), *body(596),
          *[(x, y, 11, text) for y, row in ((500, ("Season", "Lamps", "Cost")), (480, ("Spring", "40", "310")), (460, ("Autumn", "25", "190")))
            for x, text in zip((80, 200, 320), row)],
          *[(72, y, 420, y) for y in (514, 494, 474, 454)], *[(x, 454, x, 514) for x in (72, 190, 310, 420)],
          (72, 420, 16, "Next year"), *body(396)]


def scan(data: bytes) -> bytes:
    """The same pages as pictures, without any text."""
    from liteparse import LiteParse
    from PIL import Image

    shots = LiteParse(ocr_enabled=False, extract_screenshots=True, dpi=200, quiet=True).parse(data).screenshots
    pictures = [Image.open(io.BytesIO(shot.image_bytes)).convert("L") for shot in shots]
    out = io.BytesIO()
    pictures[0].save(out, "PDF", resolution=200, save_all=True, append_images=pictures[1:])
    return out.getvalue()


def read(data: bytes, **options):
    return asyncio.run(Reader(Settings()).read_bytes(data, "report.pdf", **options))


def test_headings_paragraphs_and_tables():
    page = read(make_pdf(REPORT, title="Lamps 2026"))
    assert page.ok and page.mode == "pdf" and page.title == "Lamps 2026" and not page.note
    assert "# Annual lamp report" in page.markdown and "# Repairs by season" in page.markdown
    assert " ".join(WORDS) in page.markdown.replace("\n", " ")  # the lines of a paragraph are joined
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in page.markdown.splitlines() if line.startswith("|")]
    assert ["Season", "Lamps", "Cost"] in rows and ["Autumn", "25", "190"] in rows


def test_page_marks_stand_alone():
    """Some Markdown readers do not see a heading right below a comment."""
    text = read(make_pdf(REPORT, [(72, 720, 24, "Second page"), *body(680)])).markdown
    assert text.startswith("<!-- page 1 -->\n\n#") and "\n\n<!-- page 2 -->\n\n#" in text


def test_outline_and_section():
    data = make_pdf(REPORT)
    assert [s["title"] for s in read(data, outline=True).sections] == ["Annual lamp report", "Repairs by season", "Next year"]
    part = read(data, section="Repairs by season")
    assert part.ok and "Autumn" in part.markdown and "Next year" not in part.markdown


def test_repeated_headers_once():
    pages = [[(72, 760, 9, "Lamp Quarterly, volume 7"), (72, 700, 20, f"Part {word}"), *body(660), *body(560)] for word in ("one", "two", "three", "four")]
    data = make_pdf(*pages)
    assert read(data).markdown.count("Lamp Quarterly") == 1
    assert read(data, raw=True).markdown.count("Lamp Quarterly") == 4


def test_a_line_whose_number_is_not_the_page_stays():
    """Eight invoices in one file: the engine takes "Invoice 4417" and the total for headers and footers."""
    numbers = (4417, 4502, 4391, 4688, 4420, 4777, 4301, 4999)
    data = make_pdf(*[[(72, 740, 18, f"Invoice {n}"), (72, 715, 11, f"Date: 2026-0{i}-1{i}"), *body(660), (72, 90, 11, f"Total due: {n % 97}.50 EUR"),
                       (72, 60, 9, "Lamp Shop Ltd, 5 Harbour Street"), (300, 40, 9, f"Page {i} of 8")] for i, n in enumerate(numbers, 1)])
    text = read(data).markdown
    for i, n in enumerate(numbers, 1):
        assert text.count(f"Invoice {n}") == 1 and f"Date: 2026-0{i}-1{i}" in text and f"Total due: {n % 97}.50 EUR" in text
    assert text.count("Lamp Shop Ltd") == 1 and "Page 3 of 8" not in text  # once, and not at all
    assert text.index("Invoice 4502") > text.index("<!-- page 2 -->") > text.index("Total due: 52.50")


def test_titles_that_count_the_pages_stay():
    text = read(make_pdf(*[[(72, 700, 20, f"Part {n}"), *body(660)] for n in range(1, 7)])).markdown
    assert all(f"Part {n}\n" in text for n in range(1, 7))


def test_quotes_and_dashes_stay():
    data = make_pdf([(72, 700, 11, "The light is \x93warm\x94 \x96 it\x92s an old lamp"), *body(660)])
    data = data.replace(b"/Helvetica >>", b"/Helvetica /Encoding /WinAnsiEncoding >>")
    assert "\u201cwarm\u201d \u2013 it\u2019s" in read(data).markdown


def test_long_file(monkeypatch):
    data = make_pdf(*[[(72, 700, 11, f"Order {n * 7} was repaired in the shop and sold"), *body(660)] for n in range(1, 1004)])
    page = read(data)
    assert "Order 7021 was" in page.markdown and not page.note
    monkeypatch.setattr(P, "MOST_PAGES", 5)
    page = read(data)
    assert "Order 35 was" in page.markdown and "Order 42 was" not in page.markdown and page.note == "only the first 5 of 1,003 pages were read"


def test_locked():
    from pypdf import PdfWriter

    writer = PdfWriter(clone_from=io.BytesIO(make_pdf(REPORT)))
    writer.encrypt("secret")
    out = io.BytesIO()
    writer.write(out)
    page = read(out.getvalue())
    assert not page.ok and page.error == "the PDF is locked with a password"


def test_damaged_file_falls_back_to_plain_text(monkeypatch):
    monkeypatch.setattr(P, "_parse", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("PDF error: invalid PDF format")))
    page = read(make_pdf([(72, 700, 11, "# 7 lamps")]), outline=True)
    assert page.ok and "without headings" in page.note and page.sections == []


@pytest.mark.parametrize("data", [b"%PDF-1.4\n", b"%PDF-1.7\n" + b"\0" * 500])
def test_broken_file(data):
    page = read(data)
    assert not page.ok and page.error.startswith("could not read the PDF")


def test_scan_without_language_files(monkeypatch, tmp_path):
    monkeypatch.setattr(P, "cache_folder", lambda: tmp_path)
    data = scan(make_pdf(REPORT))
    page = read(data)
    assert not page.ok and "pagelamp setup --ocr" in page.error


def test_some_pages_are_scans(monkeypatch, tmp_path):
    from pypdf import PdfReader, PdfWriter

    monkeypatch.setattr(P, "cache_folder", lambda: tmp_path)
    writer = PdfWriter()
    for data in (make_pdf(REPORT), scan(make_pdf(REPORT))):
        for one in PdfReader(io.BytesIO(data)).pages:
            writer.add_page(one)
    out = io.BytesIO()
    writer.write(out)
    page = read(out.getvalue())
    assert page.ok and "Annual lamp report" in page.markdown
    assert page.note.startswith("1 of 2 pages are scans without text and are missing here")


@pytest.mark.skipif("eng" not in P.ocr_languages(), reason="needs `pagelamp setup --ocr`")
def test_scan_is_read():
    page = read(scan(make_pdf(REPORT)))
    assert page.ok and "text recognition" in page.note
    for words in ("Annual lamp report", "Repairs by season", "forty lanterns", "harbour towns", "Autumn"):
        assert words in page.markdown


class _Answer:
    def __init__(self, status):
        self.status_code = status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def raise_for_status(self):
        pass

    def iter_bytes(self, _size):
        yield b"language"


def test_setup_ocr(monkeypatch, tmp_path, capsys):
    import httpx

    asked = []
    monkeypatch.setattr(P, "cache_folder", lambda: tmp_path)
    monkeypatch.setattr(httpx, "stream", lambda _m, url, **_k: asked.append(url) or _Answer(404 if "zzz" in url else 200))
    for wanted, code in ((["--ocr"], 0), (["--ocr", "deu+chi_sim"], 0), (["--ocr", "zzz"], 1), (["--ocr", "../../x"], 1)):
        with pytest.raises(SystemExit) as end:
            main(["setup", *wanted])
        assert end.value.code == code
    assert P.ocr_languages() == ["chi_sim", "deu", "eng"] and len(asked) == 4  # the odd name was never asked for
    assert sorted(p.name for p in (tmp_path / "tessdata").iterdir()) == ["chi_sim.traineddata", "deu.traineddata", "eng.traineddata"]
    assert "no text recognition file for 'zzz'" in capsys.readouterr().err


def test_options_may_come_first(tmp_path, capsys):
    path = tmp_path / "report.pdf"
    path.write_bytes(make_pdf(REPORT))
    with pytest.raises(SystemExit) as end:
        main(["--outline", str(path)])
    assert end.value.code == 0 and "Repairs by season" in capsys.readouterr().out


def test_star_stands_for_files(tmp_path):
    for name in ("b.pdf", "a.pdf", "c.txt"):
        (tmp_path / name).write_bytes(b"x")
    assert _files_of([str(tmp_path / "*.pdf"), "https://x.test/a?b=*"]) == [str(tmp_path / "a.pdf"), str(tmp_path / "b.pdf"), "https://x.test/a?b=*"]
    assert _files_of([str(tmp_path / "*.doc")]) == [str(tmp_path / "*.doc")]
