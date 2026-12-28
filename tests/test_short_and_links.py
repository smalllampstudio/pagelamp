"""Short pages stay readable without a browser; link addresses only when asked for."""
import http.server
import threading

import pytest

from pagelamp.browser import NoBrowser
from pagelamp.core import Reader, Settings, drop_link_targets, extract_main
from pagelamp.mcp_server import build_server

SENTENCE = ("This domain is for use in documentation examples without needing permission. "
            "This is not a service; avoid relying on it.")
PAGES = {
    "/example": f"<html><head><title>Example Domain</title></head><body><p>{SENTENCE}</p>"
                "<script src=/s.js></script></body></html>",
    "/tiny": "<html><head><title>Tiny</title></head><body><h1>Hello</h1><p>It works.</p></body></html>",
    "/shell": "<html><head><title>App</title></head><body><header>My App</header>"
              f"<p>{SENTENCE}</p><div id=\"root\"></div><script src=/app.js></script></body></html>",
    "/scripted": "<html><head><title>News</title></head><body><h1>Latest news today</h1>"
                 "<div class=ad></div><p>Welcome to the front page of our site.</p><script src=/app.js></script></body></html>",
    "/noscript": "<html><body><p>Please enable JavaScript to run this app and see the content.</p>"
                 "<script src=/app.js></script></body></html>",
    # A shop: a long menu, a footer, and goods that a script puts in.
    "/menu-only": "<html><head><title>Shirts</title></head><body><div class='top'><ul>"
                  + "".join(f"<li class='site-nav__item'><a href='/c/{i}'>Shirts of kind {i}</a></li>" for i in range(80))
                  + f"</ul></div><h1>Shirts and polos</h1><div class='goods'></div><footer><p>{SENTENCE}</p></footer><script src=/app.js></script></body></html>",
    "/links": "<html><head><title>Links</title></head><body><article><h1>Guide</h1>"
              + "".join(f"<p>Paragraph {i} explains the setup in full and points to "
                        f"<a href='/page_({i})'>the page about step {i}</a> for the details.</p>" for i in range(12))
              + "</article></body></html>",
}


@pytest.fixture(scope="module")
def pages():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGES.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "").encode())

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def no_browser(monkeypatch):
    monkeypatch.delenv("PAGELAMP_BROWSER", raising=False)
    """As on a machine where `pagelamp setup` was never run."""
    tried = []

    async def missing(self):
        tried.append(1)
        raise NoBrowser("no browser found")

    monkeypatch.setattr(Reader, "_get_browser", missing)
    return tried


def _settings():
    return Settings(allow_private_hosts=True, per_host_delay=0)


@pytest.mark.parametrize("path,expected", [("/example", "documentation examples"), ("/tiny", "It works")])
async def test_short_complete_page_never_opens_the_browser(pages, no_browser, path, expected):
    async with Reader(_settings()) as r:
        page = await r.read(pages + path)
    assert page.ok and page.mode == "http", page.error
    assert expected in page.markdown
    assert not no_browser


async def test_short_page_with_scripts_is_kept_when_the_browser_is_missing(pages, no_browser):
    async with Reader(_settings()) as r:
        page = await r.read(pages + "/scripted")
    assert no_browser, "a short page with scripts should still try the browser"
    assert page.ok and "front page of our site" in page.markdown
    assert "pagelamp setup" in page.note


async def test_a_long_menu_does_not_hide_that_the_content_is_missing(pages, no_browser):
    async with Reader(_settings()) as r:
        page = await r.read(pages + "/menu-only")
    assert no_browser, "the goods come from a script"
    assert page.ok and "Shirts of kind 7" in page.markdown and "pagelamp setup" in page.note


async def test_control_characters_do_not_break_a_page():
    html = "<html><body><h1>A\x00b</h1><p>One\x01 two\fthree &#0;four &#x1f;five &#12;six &#31;seven &#38; eight.</p></body></html>"
    async with Reader(_settings()) as r:
        page = await r.read_bytes(html.encode(), "page.html")
    assert page.markdown.split() == "# Ab One two three four five six seven & eight.".split()


@pytest.mark.parametrize("path", ["/shell", "/noscript"])
async def test_app_shell_still_asks_for_the_browser(pages, no_browser, path):
    async with Reader(_settings()) as r:
        page = await r.read(pages + path)
    assert no_browser and not page.ok
    assert "pagelamp setup" in page.error


async def test_mcp_include_links_controls_link_addresses(pages):
    server = build_server(_settings())
    try:
        for tool, arg in (("read_page", {"url": pages + "/links"}), ("read_pages", {"urls": [pages + "/links"]})):
            plain = str(await server.call_tool(tool, arg))
            assert "the page about step 3 for the details" in plain
            assert "/page_(" not in plain
            full = str(await server.call_tool(tool, {**arg, "include_links": True}))
            assert "[the page about step 3](" in full and "/page_(3)" in full
    finally:
        await server._pagelamp_reader.close()


async def test_pieces_without_links_join_up(pages):
    async with Reader(_settings()) as r:
        whole = await r.read(pages + "/links", links=False)
        first = await r.read(pages + "/links", links=False, max_chars=500)
        rest = await r.read(pages + "/links", links=False, start=first.next_start)
        with_links = await r.read(pages + "/links")
    assert first.total_chars == len(whole.markdown)
    assert whole.markdown.endswith(rest.markdown)
    assert "/page_(3)" in with_links.markdown  # the command line keeps its links


@pytest.mark.parametrize("md,expected", [
    ("a [b](https://x.test/y) c", "a b c"),
    ("[b](https://x.test/a_(c)) d", "b d"),
    ('[b](https://x.test "t (1)") d', "b d"),
    (r"x<sup>[\[1\]](https://x.test#n)</sup>", r"x<sup>\[1\]</sup>"),
    ("[`code`](https://x.test)", "`code`"),
    ("[![logo](i.png)](https://x.test)", "logo"),
    ("`[a](b)` stays", "`[a](b)` stays"),
    ("```\n[a](b)\n```\n[a](b)", "```\n[a](b)\n```\na"),
    ("~~~md\n[a](b)\n~~~", "~~~md\n[a](b)\n~~~"),
    ("- [x] done, f[0](not closed", "- [x] done, f[0](not closed"),
    (r"\[a\](b)", r"\[a\](b)"),
    ("[a](x)[b](y)", "a b"),
])
def test_drop_link_targets(md, expected):
    assert drop_link_targets(md) == expected


def test_drop_link_targets_is_quick_on_hostile_text():
    import time
    start = time.perf_counter()
    for s in ("[" * 200_000, "](" * 100_000, "[a](" * 50_000, "`" * 200_000, "`a``b" * 40_000):
        drop_link_targets(s)
    assert time.perf_counter() - start < 5


@pytest.mark.parametrize("layout", ["headings", "sections"])
def test_infobox_comes_after_the_introduction(layout):
    """Wikipedia wraps each part in a <section>; other wikis put everything side by side."""
    para = "<p>" + "Markdown is a lightweight markup language for formatted text. " * 6 + "</p>"
    box = ("<table class='infobox vevent'><tr><th>Developed by</th><td>John Gruber</td></tr>"
           "<tr><th>Initial release</th><td>March 9, 2004</td></tr></table>")
    heading = "<div class='mw-heading mw-heading2'><h2>History</h2></div>"
    if layout == "headings":
        inner = box + para + para + heading + para
    else:
        inner = f"<section>{box}{para}{para}</section><section>{heading}{para}</section>"
    md = extract_main(f"<html><body><main><h1>Markdown</h1><div class='mw-parser-output'>{inner}</div></main></body></html>")
    assert md.index("lightweight markup") < md.index("John Gruber") < md.index("History")


def test_wiki_pages_have_no_made_up_author():
    from pagelamp.core import page_metadata
    body = "<body><p>Text.</p><div class='author'>Authority control databases</div></body></html>"
    wiki = "<html><head><meta name=\"generator\" content=\"MediaWiki 1.48\"><meta name='author' content='Ann Lee'></head>"
    assert page_metadata(wiki + body, "https://w.test/")["author"] == ""
    assert page_metadata("<html><head><meta name='author' content='Ann Lee'></head>" + body, "https://w.test/")["author"] == "Ann Lee"


def test_what_counts_as_an_app_shell():
    from pagelamp.core import short_page_kind
    js = "<script src=/a.js></script>"
    for mount in ('<div id="root"></div>', "<div id=app></div>", '<div class="x" id="__next"> </div>', "<app-root></app-root>"):
        assert short_page_kind(mount + js, "Loading") == "shell", mount
    assert short_page_kind("<div class=ad></div><p>Short.</p>" + js, "Short.") == "unsure"
    assert short_page_kind('<p>Hi</p><script type="application/ld+json">{}</script>', "Hi") == "complete"


def test_short_page_check_is_quick_on_hostile_html():
    import time

    from pagelamp.core import short_page_kind
    start = time.perf_counter()
    for s in ("<div id=root>" + " " * 200_000, "<div id=root" * 30_000, ("<div id=root>" + " " * 300) * 600,
              "<div " + "id=root " * 30_000, "<p>" * 80_000, "<script " * 60_000, "<div id" + " " * 200_000):
        short_page_kind("<script src=a></script>" + s, "")
    assert time.perf_counter() - start < 3
