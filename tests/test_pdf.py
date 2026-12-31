"""PDFs: headings, paragraphs, tables, scans, and files that cannot be read."""
import asyncio
import io
import re

import pytest

from pagelamp import Reader, Settings
from pagelamp import pdf as P
from pagelamp.cli import _files_of, main


def make_pdf(*pages, title="") -> bytes:
    """A PDF from pages of (x, y, size, text) and (x1, y1, x2, y2) lines; sizes of 14 and more are bold, below 0 stand on their side."""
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
                place = f"{x} {y} Td" if size > 0 else f"0 1 -1 0 {x} {y} Tm"
                draw.append(f"BT /{'B' if size >= 14 else 'F'} {abs(size)} Tf {place} ({text}) Tj ET")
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


def test_a_batch_of_invoices():
    """The engine can leave out headers and footers, and takes "Invoice 4417" and the total for them."""
    numbers = (4417, 4502, 4391, 4688, 4420, 4777, 4301, 4999)
    data = make_pdf(*[[(72, 740, 18, f"Invoice {n}"), (72, 715, 11, f"Date: 2026-0{i}-1{i}"), *body(660), (72, 90, 11, f"Total due: {n % 97}.50 EUR"),
                       (72, 60, 9, "Lamp Shop Ltd, 5 Harbour Street"), (300, 40, 9, f"Page {i} of 8")] for i, n in enumerate(numbers, 1)])
    text = read(data).markdown
    for i, n in enumerate(numbers, 1):
        assert text.count(f"Invoice {n}") == 1 and f"Date: 2026-0{i}-1{i}" in text and f"Total due: {n % 97}.50 EUR" in text
    assert text.index("Invoice 4502") > text.index("<!-- page 2 -->") > text.index("Total due: 52.50")


def forms(last, count=20):
    """A batch of forms: `last(n)` is the last line of form n, below a gap."""
    words = " ".join(WORDS).split()
    return [[*body(720, [" ".join(words[(n * 7 + k * 5) % 24:][:6]) for k in range(14)]), *([last(n)] if isinstance(last(n), tuple) else last(n))] for n in range(1, count + 1)]


@pytest.mark.parametrize("pages", [
    [[(72, 750, 11, "David Thompson, 18 King Street, Leeds, www.example.org/anna"), *body(690)]],
    forms(lambda n: (72, 90, 11, f"The extinguisher has {'failed' if n in (5, 11) else 'passed'} the inspection")),
    forms(lambda n: [(72, 90, 11, "Vegetarian meal wanted"), *[(400, 90, 11, "X")] * (n % 3 > 0)]),
    forms(lambda n: [(72, 90, 11, "Points reached in the test"), (72, 66, 11, str(8 + n * 7 % 23))], 36),
    forms(lambda n: [(72, 760, 11, "Lamp Quarterly, volume 7"), (300, 60, 11, str(500 + n))]),
    [[(20, 200, -8, "This publication is available free of charge"), *body(700), *body(500), (72, 300, 11, "The code is at https://example.org/lamps for all to read"),
      *body(286), *body(200)] for n in range(12)],
], ids=["resume", "passed", "cross", "points", "journal", "margin note"])
def test_no_word_is_lost(pages):
    parts = re.split(r"<!-- page \d+ -->", read(make_pdf(*pages)).markdown)[-len(pages):]
    for page, text in zip(pages, parts):
        text = re.sub(r"[\s\\]", "", text)
        assert [item[3] for item in page if item[2] > 0 and re.sub(r"\s", "", item[3]) not in text] == []


@pytest.mark.parametrize("lines", [
    [["12/06/2026", "Dear Anna,"], ["13/06/2026", "Dear Tom,"], ["14/06/2026", "Dear Lucia,"]],
    [["2019", "The first year"], ["2020", "The second year"], ["2021", "The third year"]],
    [["41%", "of the guests"], ["48%", "of the staff"], ["55%", "of the owners"]],
    [["Table 1", "Anna Berg"], ["Table 2", "Tom Reed"], ["Table 3", "Lucia Rossi"]],
    [["Invoice 1", "Berg Hotels"], ["Invoice 2", "Reed Marine"], ["Invoice 3", "Berg Hotels"]],
    [["Do you drive?", "Yes"], ["Do you smoke?", "Yes"], ["Do you swim?", "Yes"]],
    [["Handout for day 1 of the course", "Oil"], ["Handout for day 2 of the course", "Wick"], ["Handout for day 3 of the course", "Glass"]],
])
def test_short_forms_keep_every_line_in_its_place(lines):
    pages = [[(72, 740 - 22 * n, 11, line) for n, line in enumerate([*page, *WORDS])] for page in lines]
    pages = [[*page, (72, 60, 11, "Total"), (400, 60, 11, f"{n},204.10")] for n, page in enumerate(pages, 3)]
    text = " ".join(re.sub(r"[#*]", "", read(make_pdf(*pages)).markdown).split())
    for n, page in enumerate(lines, 1):
        assert f"<!-- page {n} --> {' '.join([*page, *WORDS])} Total {n + 2},204.10" in text


def test_empty_pages_are_no_scans():
    assert not read(make_pdf(REPORT, [], REPORT)).note
    page = read(make_pdf([]))
    assert not page.ok and "scan" not in page.error


def test_titles_that_count_the_pages_stay():
    text = read(make_pdf(*[[(72, 700, 20, f"Part {n}"), *body(660)] for n in range(1, 7)])).markdown
    assert all(f"# Part {n}\n" in text for n in range(1, 7))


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
    assert page.note.startswith("a picture fills 1 of the 2 pages")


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


def test_a_value_that_is_also_a_command(tmp_path, capsys):
    path = tmp_path / "a.pdf"
    path.write_bytes(make_pdf([(72, 720, 24, "Setup"), *body(680), (72, 600, 24, "Use"), *body(560)]))
    with pytest.raises(SystemExit) as end:
        main(["--full-page", "--section", "setup", str(path)])
    assert not end.value.code and "# Setup" in capsys.readouterr().out


def test_options_in_front(tmp_path, capsys):
    path, out = tmp_path / "a.pdf", tmp_path / "a.md"
    path.write_bytes(make_pdf(REPORT))
    for words in (["-o", str(out), str(path)], ["--full-page", "read", "-o", str(out), str(path)]):
        out.unlink(missing_ok=True)
        with pytest.raises(SystemExit) as end:
            main(words)
        assert not end.value.code and "# Annual lamp report" in out.read_text()


def test_a_stamp_on_a_scan_is_not_its_text(monkeypatch, tmp_path):
    """Phone apps write their name on every page they scan, courts a line with the case."""
    from pypdf import PdfReader, PdfWriter, Transformation

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(scan(make_pdf(REPORT, REPORT)))))
    for page in writer.pages:
        stamp = PdfReader(io.BytesIO(make_pdf([(150, 20, 9, "Scanned with CamScanner")]))).pages[0]
        page.merge_transformed_page(stamp, Transformation().scale(float(page.mediabox.width) / 612))
    out = io.BytesIO()
    writer.write(out)
    monkeypatch.setattr(P, "ocr_folder", lambda: tmp_path)
    assert read(out.getvalue()).note.startswith("a picture fills 2 of the 2 pages")


def test_text_that_can_be_read_is_never_replaced():
    from types import SimpleNamespace as Box

    def page(text, *reasons, picture=0.0):
        return Box(text=text, height=792, text_items=[], complexity=Box(
            reasons=list(reasons), image_coverage=picture, largest_image_coverage=picture, full_page_image=picture > .9, text_length=len(text)))
    words = " ".join(WORDS)
    assert not P._is_scan(page(words, "garbled")) and not P._is_scan(page(words, "garbled", "no-text"))
    assert P._is_scan(page("\x03-\x07\x05 \x0e\x0f\x03 fi \x10\x08", "garbled"))
    assert P._is_scan(page("", "no-text", picture=.6)) and not P._is_scan(page("", "no-text"))


def test_lines_of_chinese_are_joined_without_a_space():
    assert P._tight("稳定的灯光很 受欢迎。 春天 PageLamp 灯", "稳定的灯光很\n受欢迎。\n春天 PageLamp 灯") == "稳定的灯光很受欢迎。春天 PageLamp 灯"
    assert P._tight("第一章 总则", "第一章 总则") == "第一章 总则"


def pieces(*lines, lean=0.0):
    """Pieces of lines as text recognition gives them: (x, y, text), each as high as its letters."""
    from types import SimpleNamespace

    high = lambda text: 8 if re.search(r"[bdfhkltA-Z]", text) else 5
    return [SimpleNamespace(x=x + 4.5 * at, y=y + lean * (x + 4.5 * at) - high(word), width=4.2 * len(word), height=high(word), text=word)
            for x, y, text in lines for at, word in ((m.start(), m[0]) for m in re.finditer(r"\S+", text))]


def test_a_scan_is_read_in_order():
    from pagelamp.scans import read_scan

    left = ["so one can see a lamp as it was in", "a small town on the coast. No one", "was on the pier as the sun rose, so", "some of us ran to the har-", "bour."]
    right = ["In the end we saw no one at all on", "the sea. A man ran on as if a storm", "were near, and none of us could see", "a reason for it, so we went home."]
    page = [(60, 40, "A lamp on the coast"), *[(60, 80 + 12 * n, line) for n, line in enumerate(left)], *[(260, 80 + 12 * n, line) for n, line in enumerate(right)]]
    for lean in (0, .012):
        assert read_scan(pieces(*page, lean=lean)).split("\n\n") == [
            "A lamp on the coast", "\n".join(left[:3]) + "\nsome of us ran to the harbour.", "\n".join(right)]
    table = [(x, 40 + 12 * n, cell) for n, row in enumerate(("Lamp Oil Price", "Brass yes 40", "Tin no 25", "Glass yes 31")) for x, cell in zip((60, 200, 340), row.split())]
    assert read_scan(pieces(*table)).split() == "Lamp Oil Price Brass yes 40 Tin no 25 Glass yes 31".split()
    assert read_scan([]) == ""


def test_a_scan_with_a_stamp_or_askew():
    from pagelamp.scans import read_scan

    some = " ".join(WORDS).split()
    left, right = ([" ".join(some[(n * k) % 22:][:7])[:40] for n in range(30)] for k in (5, 7))
    columns = [(x, 100 + 12 * n, line) for x, side in ((60, left), (300, right)) for n, line in enumerate(side)]
    title = "Harbour news of the north of the town and the coast in one issue for all to see"
    bill = [(x, 200 + 16 * n, cell) for n, row in enumerate(("Desk lamp|2|45.00|90.00", "Oak shelf|1|120.00|120.00", "Wall hook|6|3.50|21.00"))
            for x, cell in zip((60, 300, 380, 460), row.split("|"))]
    for lean in (0, .015, -.035):
        page, text = pieces(*columns, lean=lean), " ".join(left + right).split()
        assert read_scan(page + pieces((60, 88, title), lean=lean)).split() == title.split() + text
        stamp = pieces((232, 260, "COPY"), lean=lean)
        stamp[0].height, stamp[0].width, stamp[0].y = 20, 80, stamp[0].y - 8
        assert read_scan(page + stamp).split() == [*text, "COPY"]
        assert read_scan(pieces(*bill, lean=lean)).split("\n\n") == ["Desk lamp 2 45.00 90.00", "Oak shelf 1 120.00 120.00", "Wall hook 6 3.50 21.00"]
    assert read_scan(pieces((60, 40, "# 12 Hill Road"))) == "\\# 12 Hill Road"  # not a heading


def test_columns_of_a_magazine_are_no_table():
    """LiteParse can take dense columns for a table and cut through every sentence."""
    from types import SimpleNamespace as Some

    def page(cells, width=150, merged=False):
        """One line for each row, 12 points apart; merged: all of it in one cell."""
        items = [Some(x=40 + (width + 12) * at, y=100 + 12 * n, width=min(width, 4.4 * len(text)), height=9, text=text)
                 for n, row in enumerate(cells) for at, text in enumerate(row) if text]
        box = lambda i: Some(x=i.x, y=i.y, width=i.width, height=i.height)
        if merged:
            rows = [[Some(text=" ".join(i.text for i in items), bbox=Some(x=40, y=100, width=600, height=12 * len(cells)))]]
        else:
            rows = [[Some(text=text, bbox=box(Some(x=40 + (width + 12) * at, y=100 + 12 * n, width=width, height=9)) if text else None)
                     for at, text in enumerate(row)] for n, row in enumerate(cells)]
        markdown = "Before\n\n" + "\n".join("| " + " | ".join(row) + " |" for row in cells) + "\n\nAfter"
        table = Some(kind="table", header=None, rows=rows, text_item_indices=list(range(len(items))))
        return Some(markdown=markdown, vector_graphics=None, complexity=None, blocks=[Some(kind="paragraph"), table], text_items=items)

    tale = ("the keeper wrote to the office", "every month and every month the", "office sent the same answer to",
            "him with no money for a second", "lamp and none for a new stair", "so he carried the oil alone up")
    left, right = [tale[n % 6] for n in range(18)], [tale[(n + 3) % 6] for n in range(18)]
    torn = [list(row) for row in zip(left, right)]
    for merged in (False, True):
        assert P._untorn(page(torn, merged=merged)) == "\n\n".join(["Before", "\n".join(left), "\n".join(right), "After"])
    answers = [[row[0].capitalize() + ".", row[1].capitalize() + "."] for row in torn]  # one answer in each cell
    short = [["Lamp of brass", "small harbour"], ["Lamp of tin", "old town"]] * 9
    for cells in (answers, short, torn[:3]):
        assert P._untorn(page(cells)) == page(cells).markdown
    unsure = page(torn)
    unsure.blocks = unsure.blocks * 2  # which block is this table?
    assert P._untorn(unsure) == unsure.markdown


def test_an_old_scan_with_the_text_behind_it():
    """The gaps between the words are guesses there: lines of a paragraph look like rows of a table."""
    from types import SimpleNamespace as Some

    from pagelamp.scans import has_columns, is_dense

    def page(items, markdown, table):
        blocks = [Some(kind="table", header=None, rows=[], text_item_indices=table)] if table else []
        return Some(markdown=markdown, vector_graphics=None, complexity=Some(reasons=["invisible-text-layer"]), blocks=blocks, text_items=items)

    piece = lambda x, y, text, width: Some(x=x, y=y, width=width, height=8, text=text)
    some = (" ".join(WORDS) + " ").lower().split()
    lines = [" ".join((some * 9)[n * 7:n * 7 + 7]) for n in range(40)]
    left, right = lines[:20], lines[20:]
    column = lambda x, side: [piece(x, 100 + 10 * n, text, 176) for n, text in enumerate(side)]
    dense = column(40, left) + column(220, right)  # 4 points of white between them
    title = [piece(180, 80, "LAMPS OF THE COAST", 90)]
    whole = "\n\n".join(["LAMPS OF THE COAST", "\n".join(left), "\n".join(right)])
    assert is_dense(dense) and is_dense(title + dense) and not is_dense(column(40, left)) and not is_dense([])
    assert P._untorn(page(title + dense, "# LAMPS OF\n\nthe lamp", None)) == whole
    wide = column(40, left) + column(260, right)
    assert not is_dense(wide)
    assert P._untorn(page(wide, "# Lamps\n\nas it was", None)) == "# Lamps\n\nas it was"

    gaps = [(9, 21, 30), (14, 26, 33), (6, 18, 29), (11, 24, 31), (8, 16, 27)]  # the letters before each gap
    rows = [piece(40 + 5 * a, 100 + 10 * n, text[a:b].strip(), 5 * (b - a) - 9)
            for n, (text, at) in enumerate(zip(lines, gaps)) for a, b in zip((0, *at), (*at, 38))]
    false = "Before\n\n| the | lamp |\n|---|---|\n| a | b |\n\nAfter"
    assert not has_columns(rows)
    assert "|" not in P._untorn(page(rows, false, list(range(len(rows)))))
    table = [piece(x, 300 + 10 * n, cell, 5 * len(cell)) for n, row in enumerate(("Season Lamps", "Spring 40", "Autumn 25", "Winter 31"))
             for x, cell in zip((40, 200), row.split())]
    assert has_columns(table) and not has_columns([])
    assert P._untorn(page(table, false, list(range(len(table))))) == false


def test_a_link_over_several_lines_is_one():
    long = "Coyne, J.A., Orr, H.A., 2004. On the origin of species by means of natural selection, or the"
    for text, wanted in (
        ("[one](x) [two](x) [three](x) end", "[one two three](x) end"),
        ("[Boundary-](<a(1)>) [layer](<a(1)>)\n[of air](<a(1)>)", "[Boundarylayer\nof air](<a(1)>)"),
        (f"[{long}](x)\n\n[Preservation of races](x) [next](y)", f"[{long} Preservation of races](x) [next](y)"),
        ("[Buy](x)\n\n[Read more](x)", "[Buy](x)\n\n[Read more](x)"),
        ("![a](x) [b](x), [c](x)", "![a](x) [b](x), [c](x)"),
        ("[a \\[b\\]](x) [c](x)", "[a \\[b\\] c](x)"),
        ("no link [here] (x)", "no link [here] (x)"),
    ):
        assert P._whole_links(text) == wanted


def test_a_ruled_table_in_lower_case_stays_one():
    """Its cells read like sentences that go on in the row below, but the rows are drawn."""
    duties = """clean the glass of the lantern|every morning before sunrise|keeper on duty that day
fill the tank with fresh oil|every evening after sunset|keeper on duty that night
trim the wick with the scissors|twice a week, or when it smokes|assistant of the keeper
sweep the stairs of the tower|every monday before breakfast|assistant of the keeper
check the rope of the bell|once a month at low tide|office of the harbour
paint the railing of the gallery|once a year in early summer|painter from the village
test the generator in the shed|first monday of every month|electrician from the town
count the spare glasses in store|twice a year, in may and october|clerk of the harbour office
write the weather into the book|three times a day by the clock|keeper on duty that day
report broken parts to the office|as soon as they are noticed|everyone who works here"""
    rows = [row.split("|") for row in duties.splitlines()]
    page = [(x, 700 - 13 * n, 8, cell) for n, row in enumerate(rows) for x, cell in zip((45, 200, 355), row)]
    page += [(41, 709 - 13 * n, 500, 709 - 13 * n) for n in range(11)] + [(x, 579, x, 709) for x in (41, 196, 351, 500)]
    assert [line.strip("| ").replace(" | ", "|") for line in read(make_pdf(page)).markdown.splitlines() if " | " in line] == duties.splitlines()
