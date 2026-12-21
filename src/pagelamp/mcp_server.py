"""MCP server: lets Claude, Cursor and other MCP clients read web pages through PageLamp."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__
from .core import MODES, Reader, Settings

INSTRUCTIONS = (
    "PageLamp reads web pages, PDFs and Office files from a URL and returns them as Markdown. "
    "Use read_page for one URL (long pages come in pieces; follow 'Continue with start=N'), "
    "read_pages for a few at once, and list_site_pages to find pages in a docs site. "
    "It respects robots.txt and stops at CAPTCHA or bot-check pages; "
    "if a page is refused, try another source instead of retrying."
)


# Nothing is changed on the sites that are read; they are outside this machine.
HINTS = ToolAnnotations(read_only_hint=True, destructive_hint=False,
                        idempotent_hint=True, open_world_hint=True)

# The choices are listed for clients but not enforced: _mode() turns anything else into "auto".
Mode = Annotated[str, Field(
    description='"auto" (plain request first, browser only if the page needs JavaScript), '
                '"http" (never open a browser) or "browser" (always render JavaScript).',
    json_schema_extra={"enum": list(MODES)})]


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

    @server.tool(title="Read a web page or file", annotations=HINTS)
    async def read_page(
        url: Annotated[str, Field(description="Address of the page or file, e.g. "
                                  "https://example.com/report.pdf. https:// is added if missing.")],
        mode: Mode = "auto",
        full_page: Annotated[bool, Field(description="Keep menus, footers and sidebars instead of "
                                         "only the main content.")] = False,
        max_chars: Annotated[int, Field(description="Length of each piece in characters "
                                        "(1,000 to 200,000).")] = 20000,
        start_index: Annotated[int, Field(description="Where to start in the page's Markdown. Use the "
                                          "N from \"Continue with start=N\" to get the next piece.")] = 0,
        selector: Annotated[str, Field(description='CSS selector, e.g. "main" or "#pricing", to return '
                                       "only that part of the page. Empty for the usual main content.")] = "",
        include_links: Annotated[bool, Field(description="Also list the links on the page that stay on "
                                             "the same site.")] = False,
    ) -> str:
        """Read one web page, PDF, Office file, EPUB or feed from a URL and return it as Markdown.

        Use it when you have the address. For several addresses use read_pages; to find
        pages in a docs site use list_site_pages. It does not search the web.

        Long pages come back in pieces: when the text ends with "Continue with
        start=N", call again with start_index=N to get the next piece.
        If the page cannot be read (robots.txt, CAPTCHA, HTTP error), the reply says why.
        """
        try:
            page = await reader.read(url, mode=_mode(mode), raw=full_page, max_chars=_clamp(max_chars),
                                     start=max(0, int(start_index or 0)), selector=selector or None)
        except ValueError as e:
            return f"Error: {e}"
        return _format(page, include_links)

    @server.tool(title="Read several pages", annotations=HINTS)
    async def read_pages(
        urls: Annotated[list[str], Field(description="Page or file addresses, at most 10.")],
        mode: Mode = "auto",
        max_chars_each: Annotated[int, Field(description="Cut each page at this length in characters "
                                             "(1,000 to 200,000). Use read_page with start_index "
                                             "to get the rest of a cut page.")] = 15000,
    ) -> str:
        """Read up to 10 web pages or files at once and return each one's Markdown, one after another.

        A page that cannot be read is reported in its place; the others are still returned.
        """
        if len(urls) > 10:
            return "Error: read_pages takes at most 10 URLs per call."
        pages = await reader.read_many(urls, mode=_mode(mode), max_chars=_clamp(max_chars_each))
        return "\n\n---\n\n".join(_format(p) for p in pages)

    @server.tool(title="List pages of a docs site", annotations=HINTS)
    async def list_site_pages(
        url: Annotated[str, Field(description="A page in the section to list, e.g. "
                                  "https://docs.example.com/guide/. Only pages under the same "
                                  "folder are listed.")],
        max_pages: Annotated[int, Field(description="How many pages to visit (1 to 100). Each one is "
                                        "requested, so a large number takes longer.")] = 30,
    ) -> str:
        """List the pages of a docs site or section, with titles, without returning their text.

        Reads sitemap.xml and follows links under the folder of the given URL. Use it to
        find the right page, then read it with read_page.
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
