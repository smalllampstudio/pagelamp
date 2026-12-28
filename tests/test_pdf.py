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


def test_repeated_headers_once():
    pages = [[(72, 760, 9, "Lamp Quarterly, volume 7"), (72, 700, 20, f"Part {word}"), *body(660), *body(560)] for word in "one two three four five six seven eight nine".split()]
    data = make_pdf(*pages)
    assert read(data).markdown.count("Lamp Quarterly") == 1
    assert read(data, raw=True).markdown.count("Lamp Quarterly") == 9
    assert read(make_pdf(*pages[:4])).markdown.count("Lamp Quarterly") == 4  # too few to be certain


def test_a_line_whose_number_is_not_the_page_stays():
    """Eight invoices in one file: the engine takes "Invoice 4417" and the total for headers and footers."""
    numbers = (4417, 4502, 4391, 4688, 4420, 4777, 4301, 4999)
    data = make_pdf(*[[(72, 740, 18, f"Invoice {n}"), (72, 715, 11, f"Date: 2026-0{i}-1{i}"), *body(660), (72, 90, 11, f"Total due: {n % 97}.50 EUR"),
                       (72, 60, 9, "Lamp Shop Ltd, 5 Harbour Street"), (300, 40, 9, f"Page {i} of 8")] for i, n in enumerate(numbers, 1)])
    text = read(data).markdown
    for i, n in enumerate(numbers, 1):
        assert text.count(f"Invoice {n}") == 1 and f"Date: 2026-0{i}-1{i}" in text and f"Total due: {n % 97}.50 EUR" in text
    assert text.index("Invoice 4502") > text.index("<!-- page 2 -->") > text.index("Total due: 52.50")


@pytest.mark.parametrize("line", ["Invoice {}", "Certificate no. {}", "Row C Seat {}", "Day {}", "Quote ref Q-{}", "Invoice no.          {}"])
@pytest.mark.parametrize("place", [(740, 11), (740, 20), (60, 11)])
def test_numbers_that_go_up_with_the_pages_stay(line, place):
    y, size = place
    text = read(make_pdf(*[[(72, y, size, line.format(1000 + n)), *body(600)] for n in range(1, 7)])).markdown
    for n in range(1, 7):
        page = text.split(f"<!-- page {n} -->")[1].split("<!--")[0]
        assert re.sub(r" +", " ", line.format(1000 + n)) in re.sub(r" +", " ", page)


def test_the_same_answer_on_several_forms_stays():
    answers = ("yes", "yes", "no", "yes", "yes", "yes")
    text = read(make_pdf(*[[(72, 740, 11, f"Lamp {a}"), (72, 720, 11, f"Passed: {b}"), (72, 700, 11, "Rent 500.00"), *body(600)]
                           for a, b in zip("ACBDFE", answers)])).markdown
    assert re.findall(r"Passed: (\w+)", text) == list(answers) and text.count("Rent 500.00") == 6


@pytest.mark.parametrize("line", ["Page {}", "- {} -", "{} of 12", "Seite {} von 12", "{}"])
def test_page_numbers_go(line):
    text = read(make_pdf(*[[*body(600), (290, 40, 9, line.format(n))] for n in range(1, 13)])).markdown
    assert not re.search(r"\d", re.sub(r"<!-- page \d+ -->", "", text))
    text = read(make_pdf(*[[(72, 760, 9, "Lamp Quarterly"), (500, 760, 9, line.format(n)), *body(600)] for n in range(1, 13)])).markdown
    assert text.count("Lamp Quarterly") == 1 and not re.search(r"\d", re.sub(r"<!-- page \d+ -->", "", text.split("<!-- page 2")[1][5:]))


def test_what_only_looks_like_a_header_stays():
    letter = ("We are writing to tell you that the workshop on North Road will", "close for two weeks in July. Please write to the address above.")
    every = {
        "We are writing": [[(72, 740, 11, f"Dear {name}nna,"), *body(716, letter), (72, 640, 11, "Peter Holm")] for name in "ABCDEFGHIJKL"],
        "Reading plan for beginners": [[(72, 740, 18, f"Week {n}: Reading plan for beginners"), *body(690)] for n in range(1, 13)],
        "No incidents": [[item for k in range(12) for item in ((72, 750 - 60 * k, 11, f"{n * 12 + k} March"), (72, 728 - 60 * k, 11, "No incidents"))] for n in range(12)],
        "Contractors": [[(72, 760, 9, "Contract"), (72, 700, 11, f"Contractors shall deliver {n} lamps."), *body(686), (290, 40, 9, f"{n // 4}-{n % 4}")] for n in range(12)],
    }
    for words, pages in every.items():
        assert read(make_pdf(*pages)).markdown.count(words) == sum(words in item[3] for page in pages for item in page), words
    numbers = read(make_pdf(*[[(72, 740, 11, "Harbour Lamps Limited"), (480, 740, 11, str(20410 + n)), *body(690)] for n in range(24)])).markdown
    assert all(str(20410 + n) in numbers for n in range(24))


def forms(last, count=20):
    """A batch of forms: `last(n)` is the last line of form n, below a gap."""
    words = " ".join(WORDS).split()
    return [[*body(720, [" ".join(words[(n * 7 + k * 5) % 24:][:6]) for k in range(14)]), *([last(n)] if isinstance(last(n), tuple) else last(n))] for n in range(1, count + 1)]


@pytest.mark.parametrize("pages", [
    [[(72, 750, 11, "David Thompson, 18 King Street, Leeds, www.example.org/anna"), *body(690)]],
    [[(72, 740, 11, "Dear Anna,"), *body(716), (72, 90, 11, "Please book your appointment before 12 May at www.example.org/repairs")]],
    [[*body(700), (72, 60, 11, "Pay online with the code KX-4711 at https://pay.example.org before 30 June")]],
    forms(lambda n: (72, 90, 11, "Allergic to penicillin" if n in (4, 12) else "No known allergies")),
    forms(lambda n: (72, 90, 11, f"The extinguisher has {'failed' if n in (5, 11) else 'passed'} the inspection")),
    forms(lambda n: [(72, 90, 11, "Rhesus factor of the patient"), (400, 90, 11, "+-"[n in (6, 13)])]),
    forms(lambda n: (300, 60, 11, str(500 + n))),
    forms(lambda n: [(72, 60, 11, "Housekeeping checklist room"), (400, 60, 11, str(n + 10))], 36),
    forms(lambda n: (72, 60, 11, f"Observation diary, day {n} after the operation")),
    [[(72, 760, 9, "Lamp Quarterly"), (20, 200, -8, "This publication is available free of charge"), *body(700), *body(500), (72, 300, 11, "The code is at https://example.org/lamps for all to read"),
      *body(286), *body(200)] for n in range(12)],
], ids=["resume", "letter", "invoice", "allergies", "passed", "sign", "ticket", "room", "day", "margin note"])
def test_no_word_is_lost(pages):
    parts = re.split(r"<!-- page \d+ -->", read(make_pdf(*pages)).markdown)[-len(pages):]
    for page, text in zip(pages, parts):
        text = re.sub(r"[\s\\]", "", text)
        assert [item[3] for item in page if item[2] > 9 and re.sub(r"\s", "", item[3]) not in text] == []


def test_a_header_that_comes_back_is_shown_again():
    names, all_words = ("Anna Berg Hansen", "Tom Reed Olsen", "Anna Berg Hansen"), " ".join(WORDS).split()
    text = read(make_pdf(*[[(72, 760, 9, names[n // 10]), *body(690, [" ".join(all_words[(n * 7 + k * 5) % 29:][:6]) for k in range(9)])] for n in range(30)])).markdown
    shown = re.findall(r"Anna Berg Hansen|Tom Reed Olsen", text)
    assert [name for name, before in zip(shown, [None, *shown]) if name != before] == list(names) and len(shown) < 15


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
