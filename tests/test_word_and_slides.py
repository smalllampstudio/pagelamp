"""Word lists and equations, tables in slides and sheets."""
import io
import zipfile

import pytest

from pagelamp.formats import convert, kind_of

NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"')
KINDS = {0: "decimal", 1: "bullet"}


def level(n, kind, start=1):
    return (f'<w:lvl w:ilvl="{n}"><w:start w:val="{start}"/><w:numFmt w:val="{kind}"/><w:lvlText w:val="%{n + 1}."/></w:lvl>')


NUMBERING = (f'<w:numbering {NS}>' + "".join(
    f'<w:abstractNum w:abstractNumId="{a}">' + "".join(level(n, kind) for n in range(4)) + "</w:abstractNum>" for a, kind in KINDS.items())
    + '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num><w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>'
      '<w:num w:numId="3"><w:abstractNumId w:val="0"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>'
      '<w:num w:numId="4"><w:abstractNumId w:val="0"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="7"/></w:lvlOverride></w:num>'
      '</w:numbering>')


def p(text, num=None, depth=0, style=None):
    return ("<w:p><w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "")
            + (f'<w:numPr><w:ilvl w:val="{depth}"/><w:numId w:val="{num}"/></w:numPr>' if num else "")
            + f"</w:pPr><w:r><w:t>{text}</w:t></w:r></w:p>")


def word(*body, styles="", numbering=NUMBERING):
    main = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   f'<Override PartName="/word/document.xml" ContentType="{main}.document.main+xml"/>'
                   f'<Override PartName="/word/styles.xml" ContentType="{main}.styles+xml"/>'
                   f'<Override PartName="/word/numbering.xml" ContentType="{main}.numbering+xml"/></Types>')
        z.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   f'<Relationship Id="r1" Type="{rel}/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr("word/_rels/document.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   f'<Relationship Id="n1" Type="{rel}/numbering" Target="numbering.xml"/>'
                   f'<Relationship Id="s1" Type="{rel}/styles" Target="styles.xml"/></Relationships>')
        z.writestr("word/numbering.xml", numbering)
        z.writestr("word/styles.xml", f"<w:styles {NS}>{styles}</w:styles>")
        z.writestr("word/document.xml", f"<w:document {NS}><w:body>{''.join(body)}</w:body></w:document>")
    return convert("docx", buf.getvalue())[0]


def test_steps_in_steps_are_indented_by_their_marker():
    assert word(p("a", 1), p("b", 1, 1), p("c", 1, 1), p("d", 1)) == "1. a\n   1. b\n   2. c\n2. d"


def test_a_document_may_begin_with_a_list():
    assert word(p("a", 2), p("b", 2, 1), p("c", 2)) == "- a\n  - b\n- c"


def test_numbers_go_on_after_a_paragraph():
    assert word(p("a", 1), p("b", 1), p("Between."), p("c", 1)) == "1. a\n2. b\n\nBetween.\n\n3. c"
    assert word(p("a", 1), p("b", 1), p("Between."), p("c", 3)) == "1. a\n2. b\n\nBetween.\n\n1. c"
    assert word(p("a", 4), p("b", 4)) == "7. a\n8. b"


def test_nested_numbers_begin_again_under_each_step():
    assert word(p("a", 1), p("b", 1, 1), p("c", 1), p("d", 1, 1)) == "1. a\n   1. b\n2. c\n   1. d"


def test_numbers_from_a_style():
    style = '<w:style w:type="paragraph" w:styleId="Step"><w:name w:val="Step"/><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr></w:style>'
    assert word(p("a", style="Step"), p("Between."), p("b", style="Step"), styles=style) == "1. a\n\nBetween.\n\n2. b"


def test_built_in_styles_for_a_list_inside_a_list():
    """"List Bullet 2" is a list of its own with one level, that Word only sets further in."""
    numbering = f'<w:numbering {NS}>' + "".join(
        f'<w:abstractNum w:abstractNumId="{a}">{level(0, kind)}</w:abstractNum>' for a, kind in enumerate(("bullet", "bullet", "decimal", "decimal", "decimal"))
    ) + "".join(f'<w:num w:numId="{a + 1}"><w:abstractNumId w:val="{a}"/></w:num>' for a in range(5)) + "</w:numbering>"
    styles = "".join(f'<w:style w:type="paragraph" w:styleId="{name.replace(" ", "")}"><w:name w:val="{name}"/>'
                     f'<w:pPr><w:numPr><w:numId w:val="{n}"/></w:numPr></w:pPr></w:style>'
                     for n, name in enumerate(("List Bullet", "List Bullet 2", "List Number", "List Number 2", "List Number 3"), 1))
    body = (p("a", style="ListBullet"), p("b", style="ListBullet2"), p("c", style="ListBullet"), p("Then."),
            p("d", style="ListNumber"), p("e", style="ListNumber2"), p("f", style="ListNumber2"), p("g", style="ListNumber"))
    assert word(*body, styles=styles, numbering=numbering) == "- a\n  - b\n- c\n\nThen.\n\n1. d\n   1. e\n   2. f\n2. g"
    note = (*body[4:7], p("Note."), p("h", style="ListNumber2"), p("i", style="ListNumber"))
    assert word(*note, styles=styles, numbering=numbering) == "1. d\n   1. e\n   2. f\n\nNote.\n\n3. h\n\n2. i"
    deep = (p("a", style="ListNumber"), p("b", style="ListNumber2"), p("Note."), p("c", style="ListNumber2"), p("d", style="ListNumber3"))
    assert word(*deep, styles=styles, numbering=numbering) == "1. a\n   1. b\n\nNote.\n\n2. c\n   1. d"
    alone = (p("Bring:"), p("b", style="ListBullet2"), p("c", style="ListBullet2"), p("Then."), p("e", style="ListNumber2"), p("f", style="ListNumber2"))
    assert word(*alone, styles=styles, numbering=numbering) == "Bring:\n\n- b\n- c\n\nThen.\n\n1. e\n2. f"


def run(text, props=""):
    return f"<m:r>{props}<m:t>{text}</m:t></m:r>"


def equation(inner):
    return word(f"<w:p><m:oMath>{inner}</m:oMath></w:p>").strip("$").replace(" ", "")


@pytest.mark.parametrize("inner, latex", [
    (run("x=") + f'<w:ins w:id="1">{run("y")}</w:ins>' + f'<w:del w:id="2">{run("z")}</w:del>', "x=y"),
    (f"<m:eqArr><m:e>{run('a&amp;=b')}</m:e><m:e>{run('&amp;=c#(1)')}</m:e></m:eqArr>", r"\begin{aligned}a&=b\\&=c\quad(1)\end{aligned}"),
    ('<m:groupChr><m:groupChrPr><m:chr m:val="→"/></m:groupChrPr><m:e>' + run("f") + "</m:e></m:groupChr>", r"\xrightarrow{f}"),
    ('<m:groupChr><m:groupChrPr><m:chr m:val="⏞"/><m:pos m:val="top"/></m:groupChrPr><m:e>' + run("f") + "</m:e></m:groupChr>", r"\overbrace{f}"),
    (run("𝔼[X]"), r"\mathbb{E}[X]"),
    (run("X", '<m:rPr><m:scr m:val="double-struck"/></m:rPr>'), r"\mathbb{X}"),
    (run("v", '<m:rPr><m:sty m:val="b"/></m:rPr>'), r"\mathbf{v}"),
    (run("𝐯"), r"\mathbf{v}"),
    (run("𝒙"), r"\boldsymbol{x}"),
    (run("𝑥"), "x"),
    (run("𝓛"), r"\mathcal{L}"),
])
def test_equations(inner, latex):
    assert equation(inner) == latex


def test_a_document_may_hold_the_mark_of_an_equation():
    assert "5" in word(p("\U0001013c5\U0001013c"), f"<w:p><m:oMath>{run('x')}</m:oMath></w:p>")


def test_a_bar_in_a_cell_does_not_make_a_column():
    assert convert("csv", b"a,b\nx|y,z\n")[0].splitlines()[-1] == "| x\\|y | z |"


def test_a_table_after_the_points_of_a_slide():
    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "T"
    slide.placeholders[1].text_frame.text = "point"
    cells = slide.shapes.add_table(2, 2, Inches(1), Inches(1), Inches(4), Inches(1)).table
    for n in range(4):
        cells.cell(n // 2, n % 2).text = f"c{n}"
    buf = io.BytesIO()
    deck.save(buf)
    assert "- point\n\n| c0 | c1 |" in convert("pptx", buf.getvalue())[0]


def test_old_word_files_say_what_to_do():
    assert kind_of(b"\xd0\xcf\x11\xe0", "application/msword", "https://x.test/a.doc").startswith("unsupported:")


def test_slides_with_groups_breaks_and_notes():
    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = "Two\nlines"
    text = slide.shapes.add_textbox(0, 0, Inches(1), Inches(1)).text_frame.paragraphs[0]
    text.add_run().text = "be"
    text.add_run().text = "fore"
    text.add_line_break()
    text.add_run().text = "after"
    slide.shapes.add_group_shape().shapes.add_textbox(0, 0, 1, 1).text_frame.text = "in a group"
    slide.notes_slide.notes_text_frame.text = "Say this."
    grid = slide.shapes.add_table(2, 1, 0, 0, 1, 1).table
    grid.cell(0, 0).text = "Address"
    line = grid.cell(1, 0).text_frame.paragraphs[0]
    line.add_run().text = "Mill Lane 5"
    line.add_line_break()
    line.add_run().text = "Bath"
    second = deck.slides.add_slide(deck.slide_layouts[6])
    second.shapes.add_textbox(0, 0, 1, 1).text_frame.text = "last"
    buf = io.BytesIO()
    deck.save(buf)
    md, title = convert("pptx", buf.getvalue())
    assert title == "Two lines"
    assert md == "## Slide 1: Two lines\n- before after\n- in a group\n\n| Address |\n|---|\n| Mill Lane 5<br>Bath |\n\nNotes: Say this.\n\n## Slide 2\n- last"
    # the same deck with indented XML and a note that is gone
    from lxml import etree

    again = io.BytesIO()
    with zipfile.ZipFile(buf) as old, zipfile.ZipFile(again, "w") as new:
        for name in old.namelist():
            data = old.read(name)
            if name.startswith("ppt/slides/slide"):
                data = etree.tostring(etree.fromstring(data, etree.XMLParser(remove_blank_text=True)), pretty_print=True)
            if name != "ppt/notesSlides/notesSlide1.xml":
                new.writestr(name, data)
    assert convert("pptx", again.getvalue())[0] == md.replace("\n\nNotes: Say this.", "")
