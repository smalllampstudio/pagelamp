"""Pictures go back where they stood, only when asked for, and only from the text that was read."""
import http.server
import threading

import pytest

from pagelamp.core import Reader, Settings, drop_link_targets
from pagelamp.images import place_images
from pagelamp.mcp_server import build_server

P1 = ("Visual timers help people see time pass. This paragraph is long enough to count as "
      "real content, so the cleaner keeps it and the reader does not need a browser.")
P2 = ("The second part explains how the colors change while the minutes run down, so a "
      "child can tell at a glance how much of the lesson is left before the break.")
P3 = ("A last paragraph closes the article with a note on sound, because some people "
      "prefer a quiet chime at the end to a loud alarm that startles the whole room.")

ARTICLE = f"""<!doctype html><html><head><title>Timers</title></head><body>
<header><a href="/"><img src="/logo.png" alt="Timer Shop"></a></header>
<nav><a href="/">Home</a><img src="/nav-pic.png" alt="Menu picture"></nav>
<main><article><h1>Why visual timers work</h1>
<p>{P1}</p>
<figure><img src="/img/red disc.png" alt="A red disc shrinking as time passes"><figcaption>The red disc</figcaption></figure>
<p>{P2}</p>
<img src="/img/divider.png" alt="">
<img src="/img/undescribed.jpg">
<img src="/img/tiny.png" alt="Tiny thing" width="16" height="16">
<img src="data:image/png;base64,AAAA" alt="Inline data">
<pre><code>timer.start(25)
</code></pre>
<p>{P3}</p>
<img src="/img/phone.png" alt="A phone showing the timer">
<img src="/img/phone@2x.png" alt="A phone showing the timer">
</article></main>
<aside><p>Sidebar promotion text that is not part of the article at all.</p><img src="/side.png" alt="Sidebar ad"></aside>
<footer>Footer text <img src="/footer.png" alt="Footer badge"></footer>
</body></html>"""


def test_pictures_go_after_their_paragraph_with_full_addresses():
    md = f"# Why visual timers work\n\n{P1}\n\nThe red disc\n\n{P2}\n\n```\ntimer.start(25)\n```\n\n{P3}"
    out, n = place_images(md, ARTICLE, "https://example.com/blog/post")
    lines = out.split("\n\n")
    assert n == 3
    assert lines[2] == "![A red disc shrinking as time passes](https://example.com/img/red%20disc.png)"
    assert lines[1] == P1
    assert "![](https://example.com/img/undescribed.jpg)" in lines  # no alt: kept, nobody described it
    assert lines[-1] == "![A phone showing the timer](https://example.com/img/phone.png)"
    for gone in ("logo.png", "nav-pic", "divider", "tiny.png", "data:", "side.png", "footer.png", "phone@2x"):
        assert gone not in out
    assert "```\ntimer.start(25)\n```" in out


def test_picture_never_lands_inside_code():
    html = ("<body><article><pre><code>first line of the example code block\nsecond line</code></pre>"
            "<img src='/a.png' alt='Diagram'><p>Closing words of this short article here.</p></article></body>")
    md = "```\nfirst line of the example code block\n\nsecond line\n```\n\nClosing words of this short article here."
    out, n = place_images(md, html, "https://example.com/")
    assert n == 1
    assert out.index("![Diagram]") > out.index("second line\n```")


def test_nothing_to_place_leaves_text_alone():
    md = "# Title\n\nSome text that has no pictures near it at all in the page."
    assert place_images(md, "<body><p>Other words</p></body>", "https://example.com/") == (md, 0)
    assert place_images(md, "", None) == (md, 0)
    assert place_images(md, "<<<not html", None)[1] == 0


def test_dropping_link_addresses_can_keep_pictures():
    md = "See [the guide](https://x.example/g) and ![A chart](https://x.example/c.png)."
    assert drop_link_targets(md) == "See the guide and A chart."
    assert drop_link_targets(md, keep_images=True) == "See the guide and ![A chart](https://x.example/c.png)."


@pytest.fixture(scope="module")
def site():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.path == "/post"
            self.send_response(200 if ok else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(ARTICLE.encode() if ok else b"")

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


async def test_reader_adds_pictures_only_when_asked(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as reader:
        plain = await reader.read(site + "/post")
        assert plain.ok and "![" not in plain.markdown
        with_pics = await reader.read(site + "/post", images=True)
        assert "![A red disc shrinking as time passes](" + site + "/img/red%20disc.png)" in with_pics.markdown
        assert "Timer Shop" not in with_pics.markdown and "Sidebar ad" not in with_pics.markdown
        no_links = await reader.read(site + "/post", images=True, links=False)
        assert "![A phone showing the timer](" in no_links.markdown


async def test_mcp_include_images(site):
    server = build_server(Settings(allow_private_hosts=True, per_host_delay=0))
    try:
        for tool, arg in (("read_page", {"url": site + "/post"}), ("read_pages", {"urls": [site + "/post"]})):
            assert "![" not in str(await server.call_tool(tool, arg))
            assert "![A phone showing the timer](" in str(await server.call_tool(tool, {**arg, "include_images": True}))
    finally:
        await server._pagelamp_reader.close()
