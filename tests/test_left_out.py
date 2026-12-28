"""What was left out of a page, keeping it, reading one part, and which pages belong to a folder."""
import json

import pytest

from pagelamp import cli
from pagelamp.site import read_site

from test_docs_sites import HOST, SENTENCE, Host, manual, reader  # noqa: F401

PAGE = f"""<html><head><title>Lamp guide</title></head><body><nav><a href="/">Home</a> <a href="/a">Shop</a> <a href="/b">Blog</a></nav>
<main><h1>Lamp guide</h1><p>{SENTENCE * 5}</p>
<table><tr><th>Size</th><th>Price</th></tr><tr><td>S</td><td>$12</td></tr></table>
<ul class="colours"><li>Red</li><li>Blue</li></ul>
<div class="related"><h2>You may also like</h2><ul><li><a href="/x">Lamp one</a></li><li><a href="/y">Lamp two</a></li></ul></div></main>
<div hidden>Secret text of the page that nobody sees</div>
<footer><p>Opening hours: 9 to 5</p><a href="/imprint">Imprint</a></footer></body></html>"""


async def test_the_parts_left_out_are_listed(reader):  # noqa: F811
    reader.serve(Host({"/lamp": PAGE}))
    page = await reader.read(HOST + "/lamp", mode="http", why=True)
    reasons = {part["reason"]: part for part in page.left_out}
    assert "Opening hours: 9 to 5 Imprint" == reasons["footer"]["text"]
    assert "menu" in reasons and any("You may also like Lamp one" in part["text"] for part in page.left_out)
    assert not [part for part in page.left_out if "Secret" in part["text"]]  # says that it is there, not what
    assert page.left_out == sorted(page.left_out, key=lambda part: -part["chars"])
    assert page.to_dict()["left_out"] == page.left_out
    plain = await reader.read(HOST + "/lamp", mode="http")
    assert "left_out" not in plain.to_dict() and plain.markdown == page.markdown


async def test_a_part_can_be_kept(reader):  # noqa: F811
    reader.serve(Host({"/lamp": PAGE}))
    page = await reader.read(HOST + "/lamp", mode="http", keep="Footer")
    assert page.markdown.endswith(f"Opening hours: 9 to 5\n\n[Imprint]({HOST}/imprint)") and "Lamp one" not in page.markdown
    page = await reader.read(HOST + "/lamp", mode="http", keep=["footer", "related"])
    assert "Opening hours" in page.markdown and "## You may also like" in page.markdown and not page.note
    page = await reader.read(HOST + "/lamp", mode="http", keep="sidebar")
    assert "Opening hours" not in page.markdown and "no part that was left out" in page.note


async def test_a_news_story_says_what_is_not_in_it(reader):  # noqa: F811
    story = PAGE.replace("<head>", '<head><meta property="og:type" content="article">').replace(
        "<main>", "<main><article>").replace("</main>", "</article></main>").replace("<table>", f"<p>{SENTENCE * 9}</p><table>")
    reader.serve(Host({"/story": story}))
    page = await reader.read(HOST + "/story", mode="http", why=True)
    assert "Opening hours" not in page.markdown and "footer" in {part["reason"] for part in page.left_out}
    page = await reader.read(HOST + "/story", mode="http", keep="footer")
    assert "Opening hours" in page.markdown


@pytest.mark.parametrize("words", [["x"] * 21, "y" * 101, [3]])
async def test_words_to_keep_are_checked(reader, words):  # noqa: F811
    with pytest.raises(ValueError, match="keep must be"):
        await reader.read(HOST + "/lamp", keep=words)


async def test_one_part_reads_like_the_page(reader):  # noqa: F811
    reader.serve(Host({"/lamp": PAGE}))
    page = await reader.read(HOST + "/lamp", mode="http", selector="table")
    assert page.markdown == "| Size | Price |\n| --- | --- |\n| S | $12 |"
    page = await reader.read(HOST + "/lamp", mode="http", selector=".colours, .colours li, footer")
    assert page.markdown == f"- Red\n- Blue\n\nOpening hours: 9 to 5\n\n[Imprint]({HOST}/imprint)"


def run(capsys, *args):
    with pytest.raises(SystemExit) as end:
        cli.main([str(a) for a in args])
    out = capsys.readouterr()
    return end.value.code, out.out, out.err


def test_a_file_does_not_tell_its_folder(tmp_path, capsys):
    path = tmp_path / "lamp.html"
    path.write_text(PAGE.replace("Red", "<a href='red.html'>Red</a>"), encoding="utf-8")
    code, out, err = run(capsys, "read", path, "--why")
    assert code == 0 and out.startswith("<!-- lamp.html · ") and str(tmp_path) not in out and "[Red](red.html)" in out
    assert "footer <footer>: Opening hours: 9 to 5 Imprint" in err and "--keep footer" in err
    code, out, err = run(capsys, "read", path, "--json", "--keep", "footer", "--keep", "related")
    page = json.loads(out)
    assert page["url"] == str(path) and "Opening hours" in page["markdown"] and "Lamp two" in page["markdown"]
    code, out, err = run(capsys, "read", path, "--selector", "footer")
    assert out.split("-->\n")[1].strip() == "# Lamp guide\n\nOpening hours: 9 to 5\n\n[Imprint](/imprint)"
    code, out, err = run(capsys, "read", path, "--selector", ".none")
    assert code == 1 and "matches the selector" in err


def test_an_old_word_file_is_named(tmp_path, capsys):
    path = tmp_path / "old.doc"
    path.write_bytes(b"\xd0\xcf\x11\xe0" + b"\0" * 600)
    code, out, err = run(capsys, "read", path)
    assert code == 1 and "old Word (.doc)" in err and ".docx" in err


async def test_a_folder_without_its_last_slash(reader):  # noqa: F811
    links = "".join(f"<p><a href='/guides/{n}'>Guide {n}</a></p>" for n in "abc") + "<p><a href='/blog'>Blog</a> <a href='/jobs'>Jobs</a></p>"
    pages = {"/guides": manual("Guides", links), "/blog": manual("Blog"), "/jobs": manual("Jobs"),
             **{f"/guides/{n}": manual(f"Guide {n}") for n in "abc"}}
    reader.serve(Host(pages))
    result = await read_site(reader, HOST + "/guides", max_pages=20, use_sitemap=False, mode="http")
    assert [p.url.removeprefix(HOST) for p in result.pages] == ["/guides", "/guides/a", "/guides/b", "/guides/c"]


async def test_a_page_beside_others_is_not_a_folder(reader):  # noqa: F811
    links = "<p><a href='/docs/setup'>Setup</a> <a href='/docs/intro/more'>More</a> <a href='/blog'>Blog</a></p>"
    reader.serve(Host({"/docs/intro": manual("Intro", links), "/docs/setup": manual("Setup"),
                       "/docs/intro/more": manual("More"), "/blog": manual("Blog")}))
    result = await read_site(reader, HOST + "/docs/intro", max_pages=20, use_sitemap=False, mode="http")
    assert {p.url.removeprefix(HOST) for p in result.pages} == {"/docs/intro", "/docs/setup", "/docs/intro/more"}


def test_folder_by_redirect():
    from pagelamp.site import folder_of, scope_of

    start = HOST + "/guides"
    assert folder_of(start, scope_of(start), HOST + "/guides/", [])[1] == "/guides/"
    assert folder_of(start, scope_of(start), start, []) == scope_of(start)
    for other in (HOST, HOST + "/guides/", HOST + "/guide.html"):
        assert folder_of(other, scope_of(other), other + "/", []) == scope_of(other)
