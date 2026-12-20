"""MCP server: lets Claude, Cursor and other MCP clients read web pages through PageLamp."""
from __future__ import annotations

from contextlib import asynccontextmanager

from mcp.server.mcpserver import MCPServer

from . import __version__
from .core import MODES, Reader, Settings

INSTRUCTIONS = (
    "PageLamp reads web pages and PDFs and returns them as Markdown. "
    "Use read_page for one URL and read_pages for a few at once. "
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
                        max_chars: int = 40000) -> str:
        """Read one web page and return its main content as Markdown.

        Args:
            url: The page address. https:// is added if missing.
            mode: "auto" (plain request first, browser only if the page needs JavaScript),
                "http" (never open a browser) or "browser" (always render JavaScript).
            full_page: Keep menus, footers and sidebars instead of only the main content.
            max_chars: Cut the Markdown at this length so it fits in context (1,000 to 200,000).
        """
        page = await reader.read(url, mode=_mode(mode), raw=full_page, max_chars=_clamp(max_chars))
        return _format(page)

    @server.tool()
    async def read_pages(urls: list[str], mode: str = "auto",
                         max_chars_each: int = 15000) -> str:
        """Read up to 10 web pages at once. Returns each page's Markdown, one after another.

        Args:
            urls: Page addresses (at most 10).
            mode: "auto", "http" or "browser", as in read_page.
            max_chars_each: Cut each page at this length (1,000 to 200,000).
        """
        if len(urls) > 10:
            return "Error: read_pages takes at most 10 URLs per call."
        pages = await reader.read_many(urls, mode=_mode(mode), max_chars=_clamp(max_chars_each))
        return "\n\n---\n\n".join(_format(p) for p in pages)

    server._pagelamp_reader = reader  # for tests
    return server


def _clamp(max_chars: int) -> int:
    return min(max(int(max_chars or 0), 1000), 200_000)


def _mode(mode: str) -> str:
    return mode if mode in MODES else "auto"


def _format(page) -> str:
    if not page.ok:
        return f"Could not read {page.url}: {page.error}"
    head = f"Source: {page.url}\n"
    if page.title:
        head += f"Title: {page.title}\n"
    return head + "\n" + page.markdown


def run_stdio(settings: Settings | None = None) -> None:
    build_server(settings).run("stdio")
