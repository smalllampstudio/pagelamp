import time

import pytest

from pagelamp.core import Reader, Settings, looks_like_challenge, pick_markdown, truncate
from pagelamp.mcp_server import build_server


# ---- pure helpers ----

def test_pick_markdown_prefers_pruned_text():
    raw = "menu\n" * 50 + "body " * 200
    fit = "body " * 200
    assert pick_markdown(raw, fit, raw=False) == fit.strip()
    assert pick_markdown(raw, fit, raw=True) == raw.strip()


def test_pick_markdown_falls_back_when_extract_is_tiny():
    raw = "x" * 50000
    assert pick_markdown(raw, "short", raw=False) == raw
    assert pick_markdown(raw, "", raw=False) == raw
    # a real article inside a huge page of menus is kept, whatever the ratio
    assert pick_markdown(raw, "y" * 400, raw=False) == "y" * 400


def test_truncate_cuts_on_a_line_and_says_so():
    text = "\n".join(f"line {i}" for i in range(1000))
    out, cut = truncate(text, 500)
    assert cut and out.endswith("[... cut at 500 characters]")
    assert len(out) < 560
    assert truncate("short", 500) == ("short", False)
    assert truncate("anything", None) == ("anything", False)


def test_challenge_detection():
    assert looks_like_challenge("Just a moment... Checking your browser", 200)
    assert looks_like_challenge("", 403)
    assert not looks_like_challenge("A normal article about captcha design. " * 200, 200)


# ---- against the local test site ----

async def test_plain_page_uses_http_and_drops_menus(site):
    async with Reader(Settings(per_host_delay=0)) as r:
        page = await r.read(f"{site}/article")
        assert page.ok, page.error
        assert page.mode == "http"
        assert not r.browser_open  # no browser for a plain page
    assert "Why visual timers work" in page.markdown
    assert "MenuOnlyLink" not in page.markdown
    assert "FooterText" not in page.markdown
    assert page.title == "Test Article"


async def test_full_page_keeps_more(site):
    async with Reader(Settings(per_host_delay=0)) as r:
        cleaned = await r.read(f"{site}/article")
        full = await r.read(f"{site}/article", raw=True)
    assert full.chars >= cleaned.chars


async def test_robots_txt_is_respected(site):
    async with Reader(Settings(per_host_delay=0)) as r:
        page = await r.read(f"{site}/private/page")
    assert not page.ok and page.mode == "robots"


async def test_robots_txt_can_be_ignored_for_own_sites(site):
    async with Reader(Settings(per_host_delay=0, respect_robots=False)) as r:
        page = await r.read(f"{site}/private/page")
    assert page.ok


async def test_challenge_page_is_reported_not_bypassed(site):
    async with Reader(Settings(per_host_delay=0)) as r:
        page = await r.read(f"{site}/challenge")
        assert not r.browser_open  # it did not try harder with a browser
    assert not page.ok
    assert "human check" in page.error


async def test_same_site_requests_are_spaced_out(site):
    async with Reader(Settings(per_host_delay=0.5)) as r:
        start = time.monotonic()
        pages = await r.read_many([f"{site}/article", f"{site}/article", f"{site}/article"])
        took = time.monotonic() - start
    assert all(p.ok for p in pages)
    assert took >= 1.0  # three requests, two gaps of 0.5 s


async def test_max_chars(site):
    async with Reader(Settings(per_host_delay=0)) as r:
        page = await r.read(f"{site}/article", max_chars=300)
    assert page.truncated and page.chars < 360


async def test_bad_mode_is_rejected():
    async with Reader() as r:
        with pytest.raises(ValueError):
            await r.read("https://example.com", mode="stealth")


async def test_unreachable_site_fails_cleanly():
    async with Reader(Settings(per_host_delay=0, respect_robots=False)) as r:
        page = await r.read("http://127.0.0.1:9/nothing", mode="http", timeout=5)
    assert not page.ok and page.error


@pytest.mark.browser
async def test_javascript_page_falls_back_to_browser(site):
    async with Reader(Settings(per_host_delay=0, browser_idle_seconds=1)) as r:
        page = await r.read(f"{site}/js")
        assert page.ok, page.error
        assert page.mode == "browser"
        assert "RenderedMarker" in page.markdown


@pytest.mark.browser
async def test_browser_closes_when_idle(site):
    async with Reader(Settings(per_host_delay=0, browser_idle_seconds=1)) as r:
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
    server = build_server(Settings(per_host_delay=0))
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
    async with Reader(Settings(per_host_delay=0)) as r:
        page = await r.read(f"{site}/article")
    assert f"{site}/about" in page.links
    assert all(link.startswith(site) for link in page.links)


async def test_long_list_is_read_a_few_at_a_time(site):
    """Regression: 100+ URLs at once used to time out while queued."""
    async with Reader(Settings(per_host_delay=0, max_concurrent=3)) as r:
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
    async with Reader(Settings(per_host_delay=0, allow_private_hosts=False)) as r:
        page = await r.read(f"{site}/article")
    assert not page.ok and page.mode == "blocked"


async def test_pdf_is_read_as_text(site):
    async with Reader(Settings(per_host_delay=0)) as r:
        page = await r.read(f"{site}/doc.pdf")
    assert page.ok, page.error
    assert page.mode == "pdf" and "PdfMarker" in page.markdown


async def test_plain_text_and_non_pages(site):
    async with Reader(Settings(per_host_delay=0)) as r:
        txt = await r.read(f"{site}/notes.txt")
        z = await r.read(f"{site}/file.zip")
    assert txt.ok and "plain notes" in txt.markdown
    assert not z.ok and "not a web page" in z.error


async def test_one_retry_after_a_busy_answer(site):
    async with Reader(Settings(per_host_delay=0)) as r:
        page = await r.read(f"{site}/flaky")
    assert page.ok, page.error
    assert "Why visual timers work" in page.markdown
