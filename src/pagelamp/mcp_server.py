"""MCP server: lets Claude, Cursor and other MCP clients read web pages through PageLamp."""
from __future__ import annotations

from contextlib import asynccontextmanager

from mcp.server.mcpserver import MCPServer

from . import __version__
from .core import MODES, Reader, Settings

INSTRUCTIONS = (
    "PageLamp reads web pages and PDFs and returns them as Markdown. "
    "Use read_page for one URL (long pages come in pieces; follow 'Continue with start=N'), "
    "read_pages for a few at once, and list_site_pages to find pages in a docs site. "
    "It respects robots.txt and stops at CAPTCHA or bot-check pages; "
    "if a page is refused, try another source instead of retrying."
)


def build_server(settings: Settings | None = None) -> MCPServer:
    reader = Reader(settings)

    @asynccontextmanager
    async def lifespan(_server):
        try:
            yield {}
        finally:
            await reader.close()

    server = MCPServer(
        name="pagelamp",
        title="PageLamp",
        version=__version__,
        instructions=INSTRUCTIONS,
        website_url="https://github.com/smalllampstudio/pagelamp",
        lifespan=lifespan,
        log_level="WARNING",
    )

    @server.tool()
    async def read_page(url: str, mode: str = "auto", full_page: bool = False,
                        max_chars: int = 20000, start_index: int = 0,
                        selector: str = "", include_links: bool = False) -> str:
        """Read one web page or PDF and return its main content as Markdown.

        Long pages come back in pieces: when the text ends with "Continue with
        start=N", call again with start_index=N to get the next piece (the page is
        not fetched again).

        Args:
            url: The page address. https:// is added if missing.
            mode: "auto" (plain request first, browser only if the page needs JavaScript),
                "http" (never open a browser) or "browser" (always render JavaScript).
            full_page: Keep menus, footers and sidebars instead of only the main content.
            max_chars: Length of each piece (1,000 to 200,000).
            start_index: Where to start in the page's Markdown, for the next piece.
            selector: Optional CSS selector, e.g. "main" or "#pricing": only that part of the page.
            include_links: Also list the links on the page that stay on the same site.
        """
        try:
            page = await reader.read(url, mode=_mode(mode), raw=full_page, max_chars=_clamp(max_chars),
                                     start=max(0, int(start_index or 0)), selector=selector or None)
        except ValueError as e:
            return f"Error: {e}"
        return _format(page, include_links)

    @server.tool()
    async def read_pages(urls: list[str], mode: str = "auto",
                         max_chars_each: int = 15000) -> str:
        """Read up to 10 web pages at once. Returns each page's Markdown, one after another.

        Args:
            urls: Page addresses (at most 10).
            mode: "auto", "http" or "browser", as in read_page.
            max_chars_each: Cut each page at this length (1,000 to 200,000). Use read_page
                with start_index to get the rest of a cut page.
        """
        if len(urls) > 10:
            return "Error: read_pages takes at most 10 URLs per call."
        pages = await reader.read_many(urls, mode=_mode(mode), max_chars=_clamp(max_chars_each))
        return "\n\n---\n\n".join(_format(p) for p in pages)

    @server.tool()
    async def list_site_pages(url: str, max_pages: int = 30) -> str:
        """List the pages of a docs site or section, with titles, without returning their text.

        Reads sitemap.xml and follows links under the folder of the given URL. Use it to
        find the right page, then read it with read_page.

        Args:
            url: A page in the section to list, e.g. https://docs.example.com/guide/.
            max_pages: How many pages to visit (1 to 100).
        """
        from .site import read_site

        try:
            result = await read_site(reader, url, max(1, min(int(max_pages or 30), 100)),
                                     max_chars=1000)
        except ValueError as e:
            return f"Error: {e}"
        if not result.pages:
            reasons = "; ".join(f"{p.url}: {p.error}" for p in result.failed[:3])
            return f"Could not read any page under {url}. {reasons}"
        return result.llms_txt

    server._pagelamp_reader = reader  # for tests
    return server


def _clamp(max_chars: int) -> int:
    return min(max(int(max_chars or 0), 1000), 200_000)


def _mode(mode: str) -> str:
    return mode if mode in MODES else "auto"


def _format(page, include_links: bool = False) -> str:
    if not page.ok:
        return f"Could not read {page.url}: {page.error}"
    head = f"Source: {page.url}\n"
    for label, value in (("Title", page.title), ("Description", page.description),
                         ("Author", page.author), ("Published", page.published)):
        if value:
            head += f"{label}: {value}\n"
    if page.start:
        head += f"Piece starting at character {page.start} of {page.total_chars}\n"
    body = page.markdown or "(no more text on this page)"
    if include_links and page.links:
        body += "\n\nLinks on this site:\n" + "\n".join(f"- {u}" for u in page.links[:200])
    return head + "\n" + body


def run_stdio(settings: Settings | None = None) -> None:
    build_server(settings).run("stdio")
