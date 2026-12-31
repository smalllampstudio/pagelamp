import time

import pytest

import pytest

from pagelamp.core import Reader, Settings, looks_like_challenge, truncate
from pagelamp.mcp_server import build_server


# ---- pure helpers ----

def test_truncate_cuts_on_a_line_and_says_so():
    text = "\n".join(f"line {i}" for i in range(1000))
    out, cut = truncate(text, 500)
    assert cut and out.endswith("[... cut at 500 characters]")
    assert len(out) < 560
    assert truncate("short", 500) == ("short", False)
    assert truncate("anything", None) == ("anything", False)


def test_challenge_detection():
    assert looks_like_challenge("Just a moment... Checking your browser", 200)
    assert not looks_like_challenge("", 403)  # a plain 403 is reported as HTTP 403
    assert not looks_like_challenge("A normal article about captcha design. " * 200, 200)


# ---- against the local test site ----

async def test_plain_page_uses_http_and_drops_menus(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/article")
        assert page.ok, page.error
        assert page.mode == "http"
        assert not r.browser_open  # no browser for a plain page
    assert "Why visual timers work" in page.markdown
    assert "MenuOnlyLink" not in page.markdown
    assert "FooterText" not in page.markdown
    assert page.title == "Test Article"


async def test_full_page_keeps_more(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        cleaned = await r.read(f"{site}/article")
        full = await r.read(f"{site}/article", raw=True)
    assert full.chars > cleaned.chars
    assert "MenuOnlyLink" in full.markdown and "FooterText" in full.markdown


async def test_robots_txt_is_respected(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/private/page")
    assert not page.ok and page.mode == "robots"


async def test_robots_txt_can_be_ignored_for_own_sites(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0, respect_robots=False)) as r:
        page = await r.read(f"{site}/private/page")
    assert page.ok


async def test_challenge_page_is_reported_not_bypassed(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/challenge")
        assert not r.browser_open  # it did not try harder with a browser
    assert not page.ok
    assert "human check" in page.error


async def test_site_that_wants_a_declared_reader_gets_a_hint(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/declare")
    assert not page.ok and "--user-agent" in page.error


async def test_same_site_requests_are_spaced_out(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0.5)) as r:
        start = time.monotonic()
        pages = await r.read_many([f"{site}/article?n={i}" for i in range(3)])
        took = time.monotonic() - start
    assert all(p.ok for p in pages)
    assert took >= 1.0  # three requests, two gaps of 0.5 s


async def test_max_chars(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/article", max_chars=300)
    assert page.truncated and page.chars < 450 and page.next_start


async def test_bad_mode_is_rejected():
    async with Reader() as r:
        with pytest.raises(ValueError):
            await r.read("https://example.com", mode="stealth")


async def test_unreachable_site_fails_cleanly():
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0, respect_robots=False)) as r:
        page = await r.read("http://127.0.0.1:9/nothing", mode="http", timeout=5)
    assert not page.ok and page.error


@pytest.mark.browser
async def test_javascript_page_falls_back_to_browser(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0, browser_idle_seconds=1)) as r:
        page = await r.read(f"{site}/js")
        assert page.ok, page.error
        assert page.mode == "browser"
        assert "RenderedMarker" in page.markdown


@pytest.mark.browser
async def test_browser_closes_when_idle(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0, browser_idle_seconds=1)) as r:
        await r.read(f"{site}/js", mode="browser")
        assert r.browser_open
        for _ in range(40):
            if not r.browser_open:
                break
            time.sleep(0)  # let the loop run
            import asyncio
            await asyncio.sleep(0.25)
        assert not r.browser_open


# ---- MCP server ----

async def test_mcp_tools_are_listed():
    server = build_server()
    names = {t.name for t in await server.list_tools()}
    assert {"read_page", "read_pages"} <= names


async def test_mcp_read_page(site):
    server = build_server(Settings(allow_private_hosts=True, per_host_delay=0))
    try:
        result = await server.call_tool("read_page", {"url": f"{site}/article"})
        text = str(result)
        assert "Why visual timers work" in text
        refused = str(await server.call_tool("read_page", {"url": f"{site}/private/page"}))
        assert "robots.txt" in refused
        too_many = str(await server.call_tool("read_pages", {"urls": [f"{site}/article"] * 11}))
        assert "at most 10" in too_many
    finally:
        await server._pagelamp_reader.close()


async def test_same_site_links_are_listed(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/article")
    assert f"{site}/about" in page.links
    assert all(link.startswith(site) for link in page.links)
    assert not any("elsewhere.example" in link for link in page.links)


async def test_long_list_is_read_a_few_at_a_time(site):
    """Regression: 100+ URLs at once used to time out while queued."""
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0, max_concurrent=3)) as r:
        busy = peak = 0
        original = r._read

        async def counting(*a, **k):
            nonlocal busy, peak
            busy += 1
            peak = max(peak, busy)
            try:
                return await original(*a, **k)
            finally:
                busy -= 1

        r._read = counting
        pages = await r.read_many([f"{site}/slow/{i}" for i in range(12)], timeout=5)
    assert all(p.ok for p in pages), [p.error for p in pages if not p.ok]
    assert peak <= 3


async def test_private_addresses_can_be_refused(site):
    async with Reader(Settings(per_host_delay=0, allow_private_hosts=False, respect_robots=False)) as r:
        page = await r.read(f"{site}/article")
    assert not page.ok and page.mode == "blocked"


async def test_pdf_is_read_as_text(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/doc.pdf")
    assert page.ok, page.error
    assert page.mode == "pdf" and "PdfMarker" in page.markdown


async def test_plain_text_and_non_pages(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        txt = await r.read(f"{site}/notes.txt")
        z = await r.read(f"{site}/file.zip")
    assert txt.ok and "plain notes" in txt.markdown
    assert not z.ok and "not a page or a document" in z.error


async def test_one_retry_after_a_busy_answer(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/flaky")
    assert page.ok, page.error
    assert "Why visual timers work" in page.markdown


# ---- review PL-R1: private addresses, validation ----

async def test_private_default_is_off():
    assert Settings().allow_private_hosts is False


async def test_redirect_and_robots_redirect_to_private_never_connect(monkeypatch):
    """A public site that redirects (or whose robots.txt redirects) to a private
    address must not cause a connection there."""
    from aiohttp import web

    import httpcore

    import pagelamp.core as core

    async def page(_r):
        raise web.HTTPFound("http://10.255.255.1/secret")

    async def robots(_r):
        raise web.HTTPFound("http://10.255.255.1/robots.txt")

    app = web.Application()
    app.router.add_get("/go", page)
    app.router.add_get("/robots.txt", robots)
    runner = web.AppRunner(app)
    await runner.setup()
    tcp = web.TCPSite(runner, "127.0.0.1", 0)
    await tcp.start()
    port = tcp._server.sockets[0].getsockname()[1]

    # Pretend 127.0.0.1 is a public address so the local server stands in for a website.
    monkeypatch.setattr(core, "is_private_ip", lambda a, fake_ip_ok=False: a != "127.0.0.1")
    connected = []
    original = httpcore.AnyIOBackend.connect_tcp

    async def spy(self, host, port, **kw):
        connected.append(host)
        return await original(self, host, port, **kw)

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", spy)
    try:
        async with Reader(Settings(per_host_delay=0)) as r:
            result = await r.read(f"http://127.0.0.1:{port}/go", mode="http")
        assert not result.ok and result.mode == "blocked", result
        assert "10.255.255.1" not in connected
        assert connected and set(connected) == {"127.0.0.1"}
    finally:
        await runner.cleanup()


async def test_dns_failure_is_refused_when_private_blocked():
    from pagelamp.core import is_private_host
    assert await is_private_host("https://no-such-host.invalid/")


async def test_bad_addresses_and_limits(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read("file:///etc/passwd")
        assert not page.ok and page.mode == "invalid"
        page = await r.read("ftp://example.com/x")
        assert not page.ok and page.mode == "invalid"
        for bad in (dict(max_chars=-5), dict(max_chars=0), dict(timeout=0), dict(timeout=999)):
            with pytest.raises(ValueError):
                await r.read(f"{site}/article", **bad)
    with pytest.raises(ValueError):
        truncate("alpha\nbeta", -5)
    with pytest.raises(ValueError):
        Settings(max_browser_pages=0)


async def test_plain_403_is_not_called_a_captcha(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/forbidden")
    assert not page.ok and "403" in page.error and "CAPTCHA" not in page.error


async def test_duplicates_read_once(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        calls = 0
        original = r._read

        async def counting(*a, **k):
            nonlocal calls
            calls += 1
            return await original(*a, **k)

        r._read = counting
        pages = await r.read_many([f"{site}/article", f"{site}/article"])
    assert calls == 1 and len(pages) == 2 and pages[0] is pages[1]


def test_same_site_links_normalise_host_and_cap():
    from pagelamp.core import MAX_LINKS, same_site_links
    html = '<a href="http://EXAMPLE.com:80/a">a</a><a href="https://other.example/b">b</a>'
    assert list(same_site_links(html, "http://example.com/")) == ["http://EXAMPLE.com:80/a"]
    many = "".join(f'<a href="/p{i}">x</a>' for i in range(MAX_LINKS + 50))
    assert len(same_site_links(many, "http://example.com/")) == MAX_LINKS


async def test_relative_links_resolve_against_the_page(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/article", raw=True)
    assert "raw:" not in page.markdown
    assert f"({site}/about)" in page.markdown


# ---- reading in pieces, selectors, metadata, Markdown sites ----

async def test_long_page_in_pieces_fetches_once(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        fetched = 0
        original = r._read

        async def counting(*a, **k):
            nonlocal fetched
            fetched += 1
            return await original(*a, **k)

        r._read = counting
        whole = await r.read(f"{site}/article")
        parts, start = [], 0
        while True:
            piece = await r.read(f"{site}/article", start=start, max_chars=500)
            parts.append(piece.markdown.split("\n\n[... cut at")[0])
            if piece.next_start is None:
                break
            assert f"start={piece.next_start}" in piece.markdown
            start = piece.next_start
    assert fetched == 1
    assert "".join(parts) == whole.markdown
    assert whole.total_chars == len(whole.markdown)


async def test_selector_keeps_only_that_part(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/article", selector="footer")
        missing = await r.read(f"{site}/article", selector="#nothing-here")
    assert page.ok and "FooterText" in page.markdown and "Why visual timers" not in page.markdown
    assert not missing.ok and "selector" in missing.error


async def test_metadata_and_markdown_negotiation(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        meta = await r.read(f"{site}/meta")
        md = await r.read(f"{site}/docs-md")
    assert meta.description == "A page about timers." and meta.author == "Ada Example"
    assert meta.published == "2026-03-01" and meta.language == "en"
    assert md.ok and md.mode == "markdown" and md.title == "Served As Markdown"


async def test_highlighted_code_keeps_its_lines(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(f"{site}/code")
    assert "npm create vite@latest my-project\ncd my-project" in page.markdown


async def test_cache_can_be_turned_off(site):
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0, cache_seconds=0)) as r:
        await r.read(f"{site}/article")
        assert not r._cache


async def test_site_reads_section_and_builds_llms_txt(site):
    from pagelamp.site import in_scope, read_site, scope_of
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        result = await read_site(r, f"{site}/docs/a", max_pages=10)
    urls = [p.url for p in result.pages]
    assert f"{site}/docs/a" in urls and f"{site}/docs/b" in urls and f"{site}/docs/c" in urls
    assert not any("/outside" in u for u in urls)
    assert "- [Doc B]" in result.llms_txt
    assert "Body of doc C" in result.llms_full_txt
    assert in_scope("https://x.com/docs/y", scope_of("https://x.com/docs/intro"))
    assert not in_scope("https://x.com/blog/y", scope_of("https://x.com/docs/intro"))


async def test_mcp_paging_and_site_tool(site):
    from pagelamp.mcp_server import build_server
    server = build_server(Settings(allow_private_hosts=True, per_host_delay=0))
    try:
        names = {t.name for t in await server.list_tools()}
        assert {"read_page", "read_pages", "list_site_pages"} <= names
        first = str(await server.call_tool("read_page", {"url": f"{site}/article", "max_chars": 1000}))
        assert "Continue with start_index=" in first and "command line" not in first
        listing = str(await server.call_tool("list_site_pages", {"url": f"{site}/docs/a"}))
        assert "Doc B" in listing
    finally:
        await server._pagelamp_reader.close()


async def test_watch_reports_new_same_changed(site, tmp_path):
    from pagelamp.watch import check
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0, cache_seconds=0)) as r:
        first = await check(r, [f"{site}/counter"], tmp_path)
        second = await check(r, [f"{site}/counter"], tmp_path)
    assert first[0].status == "new"
    assert second[0].status == "changed" and "+" in second[0].diff and "Visit number 2" in second[0].diff


async def test_screenshot_png(site):
    import shutil
    from pathlib import Path
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        png, error = await r.screenshot(f"{site}/article")
    if error and "pagelamp setup" in error:
        pytest.skip("headless browser not installed")
    assert error is None and png[:8] == b"\x89PNG\r\n\x1a\n"


def test_long_single_page_document_is_kept_whole():
    from pagelamp.core import choose_content, long_document_share
    sections = "".join(f"<section><h2>Section {i}</h2><p>{'Requirement text for this part. ' * 40}</p></section>"
                       for i in range(60))
    html = f"<html><head><meta property='og:type' content='article'></head><body><main>{sections}</main></body></html>"
    assert long_document_share(html, "Section 3 only")
    news = (f"<html><body><article><p>{'Story text. ' * 300}</p></article>"
            f"<div id='comments'>{'<p>' + 'A reader comment here. ' * 50 + '</p>' * 1}" * 40 + "</div></body></html>")
    assert not long_document_share(news, "Story text. " * 300)
    assert choose_content("tiny", "pruned " * 10, lambda: "raw " * 100, True, long_doc=True).startswith("raw")


def test_cut_marker_inside_the_page_does_not_confuse_paging():
    from pagelamp.core import Page, _cut
    text = "intro\n\n[... cut at 10 characters]\n" + "line of text\n" * 50
    page = Page(url="u", ok=True, markdown=text, total_chars=len(text))
    first = _cut(page, 0, 100)
    assert first.next_start > 40
    assert text.startswith(first.markdown.split("\n\n[... cut at 100 characters;")[0])


def test_consent_removal_keeps_real_content():
    from pagelamp.core import drop_consent_banners
    html = ("<html><body><section id='cookie-policy'><h2>Cookie Policy</h2><p>Details</p></section>"
            "<section class='trusted-partners'><p>Acme Corp</p></section>"
            "<div id='onetrust-consent-sdk'><p>We use cookies</p></div></body></html>")
    out = drop_consent_banners(html)
    assert "Cookie Policy" in out and "Acme Corp" in out and "We use cookies" not in out


def test_scope_and_github_raw():
    from pagelamp.core import github_raw_url
    from pagelamp.site import in_scope
    assert not in_scope("https://x.com/docs/a/../../secret", ("x.com", "/docs/"))
    assert in_scope("https://x.com/docs/a/b", ("x.com", "/docs/"))
    assert github_raw_url("https://github.com/o/r/blob/main/README.md#x") == \
        "https://raw.githubusercontent.com/o/r/main/README.md"
    assert github_raw_url("https://github.com/o/r/blob/main/logo.png") is None
    assert github_raw_url("https://github.com/o/r") is None


async def test_watch_fetches_afresh_on_a_shared_reader(site, tmp_path):
    from pagelamp.watch import check
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:  # cache on
        await check(r, [f"{site}/counter"], tmp_path)
        second = await check(r, [f"{site}/counter"], tmp_path)
        assert r.settings.cache_seconds == 600
    assert second[0].status == "changed"


async def test_sitemap_stays_on_site_and_skips_duplicates(site, monkeypatch):
    from pagelamp import site as site_mod
    calls = []

    async def fake_download(url, timeout, max_bytes=None, retry=True):
        calls.append(url)

        class R:
            status_code = 200
        if url.endswith("/sitemap.xml"):
            body = (f"<urlset><loc>{site}/sub.xml</loc><loc>{site}/sub.xml</loc>"
                    f"<loc>https://other.example/sitemap.xml</loc><loc>{site}/docs/a</loc></urlset>")
        else:
            body = f"<urlset><loc>{site}/docs/b</loc><loc>https://other.example/page</loc></urlset>"
        return R(), body.encode()

    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0, respect_robots=False)) as r:
        monkeypatch.setattr(r, "_download", fake_download)
        urls = await site_mod.sitemap_urls(r, f"{site}/docs/")
    assert calls == [f"{site}/sitemap.xml", f"{site}/sub.xml"]
    assert urls == [f"{site}/docs/a", f"{site}/docs/b"]


async def test_fake_ip_range_is_blocked_unless_asked(monkeypatch):
    from pagelamp import core

    async def fake_resolve(host, port=None):
        return ["198.18.0.7"]
    monkeypatch.setattr(core, "_resolve", fake_resolve)
    async with Reader(Settings(per_host_delay=0, respect_robots=False)) as r:
        page = await r.read("https://example.com/")
    assert not page.ok and "--allow-fake-ip" in page.error


async def test_fake_ip_flag_end_to_end(monkeypatch):
    from pagelamp import core

    async def fake_resolve(host, port=None):
        return ["198.18.0.7"]
    monkeypatch.setattr(core, "_resolve", fake_resolve)
    monkeypatch.setenv("PAGELAMP_ALLOW_FAKE_IP", "1")
    assert Settings().allow_fake_ip
    assert not await core.is_private_host("https://example.com/", Settings().allow_fake_ip)


async def test_site_scope_keeps_the_folder(site):
    from pagelamp.site import read_site
    async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        result = await read_site(r, f"{site}/docs/", max_pages=10, use_sitemap=False)
    assert all("/docs/" in p.url or p.url.endswith("/docs") for p in result.pages + result.failed)
    assert not any(p.url.endswith("/outside") for p in result.pages + result.failed)


def test_wiki_section_headings_are_kept():
    from pagelamp.core import extract_main
    para = "<p>" + "Markdown is a lightweight markup language for plain text. " * 12 + "</p>"
    html = ("<html><body><div id='content'><h1>Markdown</h1>" + para +
            "".join(f'<div class="mw-heading mw-heading2"><h2 id="s{i}"><span id="a{i}"></span>Section {i}</h2>'
                    f'<span class="mw-editsection"><span class="mw-editsection-bracket">[</span>'
                    f'<a href="/w/index.php?action=edit&section={i}">edit</a>'
                    f'<span class="mw-editsection-bracket">]</span></span></div>{para}' for i in range(1, 5)) +
            "</div></body></html>")
    md = extract_main(html)
    assert "## Section 1" in md and "## Section 4" in md and "edit" not in md


async def test_words_in_custom_elements_stay_in_their_sentence():
    """The JavaScript standard links its terms with <emu-xref>; they used to vanish from pages
    that are not articles."""
    steps = "".join(f"<li>Let <var>x{i}</var> be a new empty <emu-xref href='#l'><a href='t.html#l'>List</a></emu-xref>, "
                    f"or <emu-val>undefined</emu-val> when step {i} has no value to give.</li>" for i in range(30))
    menu = "".join(f"<li><a href='/{i}'>Chapter {i}</a></li>" for i in range(60))
    html = f"<html><body><div><ul>{menu}</ul></div><div><h1>Spec</h1><ol>{steps}</ol></div></body></html>"
    async with Reader(Settings()) as r:
        text = (await r.read_bytes(html.encode(), "spec.html")).markdown
    assert text.count("[List](t.html#l)") == 30 and text.count("or undefined when step") == 30


@pytest.mark.parametrize("head", ["<title>T</title>", "<!doctype html>\n<html lang=en><meta charset=utf-8><title>T</title><!-- x --><script>a<b</script>",
                                  "<!doctype html><head><title>T</title></head>"])
async def test_page_without_a_body_tag(head):
    words = "<p>The lamp is filled with oil and lit in the evening.</p>" * 6
    async with Reader(Settings()) as r:
        for part in ("main", "article", "div"):
            page = await r.read_bytes(f"{head}<{part}><h1>Lamp</h1>{words}</{part}>".encode(), "page.html")
            assert page.ok and page.title == "T" and page.markdown.startswith("# Lamp") and page.markdown.count("filled with oil") == 6, page


def test_the_certificates_of_a_company_network_are_used(tmp_path, monkeypatch):
    import certifi

    every = open(certifi.where(), encoding="utf-8").read()
    end = "-----END CERTIFICATE-----"
    one, broken = tmp_path / "one.pem", tmp_path / "broken.pem"
    one.write_text(every.split(end)[0] + end + "\n", encoding="utf-8")
    broken.write_text("nothing", encoding="utf-8")

    def known():
        return Reader()._make_client()._transport._pool._ssl_context.cert_store_stats()["x509"]

    company = certifi.where()
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.setattr("certifi.where", lambda: str(one))
    for named, count in ((str(broken), 1), (str(tmp_path / "gone.pem"), 1), ("", 1), (company, every.count(end))):
        monkeypatch.setenv("SSL_CERT_FILE", named)
        assert known() == count
