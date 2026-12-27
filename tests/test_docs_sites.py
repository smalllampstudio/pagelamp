"""Documentation sites that answer with Markdown: which links count, and whose menus stay out."""
import httpx
import lxml.html
import pytest

from pagelamp import core
from pagelamp.site import read_site
from test_formats import make_docx

HOST = "https://docs.example.test"
SENTENCE = "This guide explains one step of the setup in enough words to count as real content. "
MENU = '<nav><a href="/en/latest/">Home</a> <a href="/en/latest/api.html">API menu entry</a></nav>'


def manual(title, body=""):
    return (f"<html><head><title>{title}</title></head><body>{MENU}<div role='main'>"
            f"<h1>{title}<a class='headerlink' href='#t'>¶</a></h1><p>{SENTENCE * 6}</p>{body}</div>"
            f"<footer>Built with Sphinx</footer></body></html>")


def with_menus(title):
    return f"[Skip to content](#main)\n\n* [Home](/en/latest/)\n* [API menu entry](/en/latest/api.html)\n\n# {title}\n\n{SENTENCE * 6}"


class Host:
    """Serves Markdown when it is asked for, HTML when not, and keeps a list of the requests."""

    def __init__(self, html=None, markdown=None, headers=None):
        self.html, self.markdown, self.headers, self.asked = html or {}, markdown or {}, headers or {}, []

    async def __call__(self, address, timeout, html_only=False, **_):
        path = httpx.URL(address).path
        self.asked.append((path, "html" if html_only else "markdown"))
        body = self.html.get(path) if html_only else self.markdown.get(path, self.html.get(path))
        kind = "text/markdown" if not html_only and path in self.markdown else "text/html"
        return (httpx.Response(200 if body else 404, headers={"Content-Type": kind, **self.headers},
                               request=httpx.Request("GET", address)), (body or "Not found").encode())


@pytest.fixture
async def reader(monkeypatch):
    async with core.Reader(core.Settings(allow_private_hosts=True, respect_robots=False)) as r:
        def serve(host):
            monkeypatch.setattr(r, "_download", host)
            return host
        r.serve = serve
        yield r


def test_markdown_links():
    text = ("[a](/a) [b](b.md \"Title\") <https://docs.example.test/c> ![logo](/logo.png) [d][ref] [mail](mailto:x@y.z)\n\n"
            "[ref]: https://docs.example.test/d\n\n`[no](/inline)`\n\n```\n[no](/fenced)\n```\n[out](https://other.test/x)\n")
    links = core.markdown_links(text, HOST + "/guide/")
    assert {HOST + "/a", HOST + "/guide/b.md", HOST + "/d"} <= set(links)
    assert not [u for u in links if "inline" in u or "fenced" in u or "logo" in u or "other.test" in u or "mailto" in u]


async def test_site_follows_links_in_markdown_pages(reader):
    reader.serve(Host(markdown={
        "/docs/start": f"# Start\n\n{SENTENCE * 6}\n\n[One](/docs/one) [Two](two.md)",
        "/docs/one": f"# One\n\n{SENTENCE * 6}\n\n[Two again](/docs/two)",
        "/docs/two.md": f"# Two\n\n{SENTENCE * 6}",
        "/docs/two": f"# Two\n\n{SENTENCE * 6}",
    }))
    result = await read_site(reader, HOST + "/docs/start", max_pages=10, use_sitemap=False, mode="http")
    assert [p.markdown.split("\n")[0] for p in result.pages] == ["# Start", "# One", "# Two"]
    assert not result.failed


async def test_menus_stay_out_and_the_site_is_remembered(reader):
    html = {"/en/latest/": manual("Welcome", "<p><a href='a.html'>Next step</a></p>"), "/en/latest/a.html": manual("Step A")}
    host = reader.serve(Host(html, {path: with_menus("x") for path in html}, {"x-rtd-project": "example"}))
    first = await reader.read(HOST + "/en/latest/", mode="http")
    assert first.mode == "http" and first.markdown.startswith("# Welcome\n")
    assert "API menu entry" not in first.markdown and "¶" not in first.markdown and "Sphinx" not in first.markdown
    assert f"[Next step]({HOST}/en/latest/a.html)" in first.markdown
    second = await reader.read(HOST + "/en/latest/a.html", mode="http")
    assert second.markdown.startswith("# Step A")
    assert host.asked == [("/en/latest/", "markdown"), ("/en/latest/", "html"), ("/en/latest/a.html", "html")]


async def test_markdown_kept_when_the_html_fails(reader):
    reader.serve(Host({}, {"/en/latest/": with_menus("Welcome")}, {"x-rtd-project": "example"}))
    page = await reader.read(HOST + "/en/latest/", mode="http")
    assert page.ok and page.mode == "markdown" and "# Welcome" in page.markdown


async def test_written_markdown_is_kept(reader):
    host = reader.serve(Host({"/guide": manual("Guide")}, {"/guide": f"# Guide\n\n{SENTENCE * 6}"}))
    page = await reader.read(HOST + "/guide", mode="http")
    assert page.mode == "markdown" and host.asked == [("/guide", "markdown")]


async def test_selector_reads_the_html(reader):
    reader.serve(Host({"/guide": manual("Guide", f"<div id='price'>Costs $12. {SENTENCE * 4}</div>")},
                      {"/guide": f"# Guide\n\n{SENTENCE * 6}"}))
    page = await reader.read(HOST + "/guide", mode="http", selector="#price")
    assert "Costs $12" in page.markdown and "# Guide" not in page.markdown


def test_docs_markdown_keeps_the_whole_document():
    html = manual("Manual", """
<aside class="footnote"><p>Added in 3.4.</p></aside>
<ul><li><p>Do this</p><div class="highlight-python"><div class="highlight"><pre>if x:
    y = "```"
</pre></div></div></li></ul>
<dl><dt><code>run(x)</code></dt><dd><p>Runs it.</p></dd></dl>
<table><thead><tr><th colspan="2">Name</th></tr></thead><tbody><tr><td>x</td><td>int | None</td></tr></tbody></table>""")
    text = core.docs_markdown(html, HOST + "/m.html")
    assert "Added in 3.4." in text and "`run(x)`" in text and "Runs it." in text
    assert '````python\nif x:\n    y = "```"\n````' in text
    assert "| Name |  |\n| --- | --- |\n| x | int \\| None |" in text
    assert core.docs_markdown("<html><body><p>No region marked.</p></body></html>", HOST) == ""


def test_merged_cells_keep_their_columns():
    root = lxml.html.fragment_fromstring(
        "<table><tr><td rowspan='2'>tall</td><td colspan='2'><p>wide</p><p>more</p></td></tr>"
        "<tr><td>11</td><td rowspan='2'>right</td></tr><tr><td>20</td><td>21</td></tr></table>", create_parent="div")
    core.square_tables(root)
    text = core.html_to_markdown(lxml.html.tostring(root, encoding="unicode"))
    assert text.splitlines() == ["| tall | wide more |  |", "| --- | --- | --- |", "|  | 11 | right |", "| 20 | 21 |  |"]


def test_word_merged_header():
    from pagelamp.formats import convert

    cell = "<w:tc>{}<w:p><w:r><w:t>{}</w:t></w:r></w:p></w:tc>"
    table = ("</w:t></w:r></w:p><w:tbl><w:tr>" + cell.format('<w:tcPr><w:gridSpan w:val="2"/></w:tcPr>', "Both") + "</w:tr><w:tr>"
             + cell.format("", "L") + cell.format("", "R") + "</w:tr></w:tbl><w:p><w:r><w:t>After")
    text, _ = convert("docx", make_docx(table))
    assert "| Both |  |\n| --- | --- |\n| L | R |" in text and "After" in text
