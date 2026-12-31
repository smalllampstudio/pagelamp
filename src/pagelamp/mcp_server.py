"""MCP server: lets Claude, Cursor and other MCP clients read web pages through PageLamp."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Annotated
from urllib.parse import urlsplit

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BeforeValidator, Field

from . import __version__
from .core import MODES, Reader, Settings

INSTRUCTIONS = (
    "PageLamp reads web pages, PDFs and Office files from a URL and returns them as Markdown. "
    "Use read_page for one URL. When you want to know something from a page, set question: only the "
    "passages that answer it come back, in the page's own words, which is far shorter. When you know the site but not "
    "the page, use ask_site: it finds the pages and returns the passages. For one part of a long page, set section to the heading you expect, "
    "or see the headings first with outline=true; or read the page in pieces. Use "
    "read_pages for a few pages at once, and list_site_pages to find pages in a docs site. "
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


# Models pass a section number as a number as often as they pass it as text.
def _section_text(value):
    if value is None:
        return ""
    if type(value) is float and value.is_integer():
        value = int(value)
    return str(value) if type(value) is int else value


Section = Annotated[str, BeforeValidator(_section_text), Field(
    description='Return only the text under one heading, with its subsections: the heading\'s name or a '
                'part of it, e.g. "Installation", or its number from the outline, e.g. "12". Empty for '
                "the whole page. "
                "With outline=true, list the headings inside that section.")]


QUESTION = (
    'What you want to know, as a full question, e.g. "How long do refunds take?". Only the passages that '
    "answer it come back, in the page's own words (up to 4,000 characters unless you set the length). ")
Words = Annotated[list[str] | str, Field(
    description='With question: 3 to 8 other words the answer or its page may use, such as the site\'s own terms, synonyms and '
                'names of options, e.g. ["refund", "return policy", "cancel order"] for "How do I get my money back?". '
                "They make finding it far more likely. Use the language of the page.")]
PIECE_CHARS, EACH_CHARS = 20000, 15000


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
                                        "(1,000 to 200,000).")] = PIECE_CHARS,
        start_index: Annotated[int, Field(description="Where to start in the page's Markdown. Use the "
                                          "N from \"Continue with start_index=N\" to get the next piece, and keep "
                                          "the other settings the same.")] = 0,
        selector: Annotated[str, Field(description='CSS selector, e.g. "main" or "#pricing", to return '
                                       "only that part of the page. Empty for the usual main content.")] = "",
        outline: Annotated[bool, Field(description="Return the page's headings, numbered and with the "
                                       "length of each section in characters, instead of its text.")] = False,
        section: Section = "",
        question: Annotated[str, Field(description=QUESTION + "Empty for the whole text. With section, only that "
                                       "section is searched.")] = "",
        words: Words = [],
        left_out: Annotated[bool, Field(description="List at the end which parts of the page are not in the "
                                        "text, with the reason. Use it when something you expected is missing.")] = False,
        keep: Annotated[str, Field(description="Keep the parts that left_out lists with this word, e.g. "
                                   '"footer" or "related". Separate several words with commas.')] = "",
        include_links: Annotated[bool, Field(description="Keep the addresses of links in the text and "
                                             "list the page's same-site links at the end. When false, "
                                             "links are shown as plain text.")] = False,
        include_images: Annotated[bool, Field(description="Keep the pictures in a web page's text as "
                                              "![description](address).")] = False,
        drop_hidden: Annotated[bool, Field(description="Omit small hidden HTML matches. Keep structured blocks and file lines.")] = False,
        keep_hidden: Annotated[bool, Field(description="Bypass checks and invisible character cleanup. "
                                             "Cannot be combined with drop_hidden.")] = False,
    ) -> str:
        """Read one web page, PDF, Office file, EPUB or feed from a URL and return it as Markdown.

        Use it when you have one address, or to continue a long page. For 2 to 10 addresses
        use read_pages; when you do not know which page of a site has the answer use ask_site;
        to list a site's pages use list_site_pages. It does not search the web and cannot sign in, so pages behind a login are not readable.

        When you want to know something from a page, set question: a long page then costs about a
        thousand tokens instead of many thousands. The passages are quoted, not summed up, and the
        reply says when nothing on the page seems to answer.

        When you need one part of a long page, such as documentation or a reference article, set
        section to the heading you expect. If there is none, the reply lists the page's sections
        or says which of them have the words. With outline=true you see the list first. A
        section is the page's own text, not a summary. Otherwise long pages come back in
        pieces: when the text ends with "Continue with start_index=N", call again with that
        to get the next piece. Pages are kept in memory for 10 minutes, so these calls do not
        load the page again.

        Requests to one site are spaced about a second apart. If the page cannot be read
        (robots.txt, CAPTCHA, HTTP error, over 25 MB), the reply starts with "Could not read"
        and gives the reason; try another source rather than the same page again.

        Use drop_hidden to omit small unstructured HTML matches or keep_hidden to bypass checks.
        Browser checks append copies without changing article selection. A copy
        may include text from an overlay the browser removed. Each copy quotes
        up to 300 characters in a section of up to 4,000 characters.
        File matches stay in place with copies at the end. File visibility is not checked.
        Only a label whose id matches the header was written by PageLamp.
        """
        try:
            page = await reader.read(url, mode=_mode(mode), raw=full_page, max_chars=_length(max_chars, PIECE_CHARS, question),
                                     start=max(0, int(start_index or 0)), selector=selector or None,
                                     links=include_links, keep_hidden=keep_hidden, drop_hidden=drop_hidden,
                                     section=section.strip() or None, outline=outline, question=question.strip() or None, words=words,
                                     why=left_out, keep=keep.split(","), images=include_images)
        except ValueError as e:
            return f"Error: {e}"
        return _format(page, include_links and not outline and not page.section)

    @server.tool(title="Read several pages", annotations=HINTS)
    async def read_pages(
        urls: Annotated[list[str], Field(description="Page or file addresses, 1 to 10, e.g. "
                                         '["https://example.com/a", "https://example.com/b.pdf"].')],
        mode: Mode = "auto",
        max_chars_each: Annotated[int, Field(description="Cut each page at this length in characters "
                                             "(1,000 to 200,000). Use read_page with start_index "
                                             "to get the rest of a cut page.")] = EACH_CHARS,
        question: Annotated[str, Field(description=QUESTION + "The same question is put to every page. Empty for "
                                       "the whole text.")] = "",
        words: Words = [],
        include_links: Annotated[bool, Field(description="Keep the addresses of links in the text. When "
                                             "false, links are shown as plain text.")] = False,
        drop_hidden: Annotated[bool, Field(description="Omit small hidden HTML matches. Keep structured blocks and file lines.")] = False,
        keep_hidden: Annotated[bool, Field(description="Bypass checks and invisible character cleanup. "
                                             "Cannot be combined with drop_hidden.")] = False,
    ) -> str:
        """Read 2 to 10 web pages or files in one call and return each one's Markdown.

        Use it when you already have several addresses, for example to compare pages or read
        the ones picked from list_site_pages. For one address, a CSS selector or the rest of
        a long page use read_page. When you do not know the pages use ask_site, or list_site_pages
        to see their addresses.

        Browser checks append copies without changing article selection. A copy
        may include text from an overlay the browser removed. Each copy quotes
        up to 300 characters in a section of up to 4,000 characters.
        File matches stay in place with copies at the end. File visibility is not checked.
        Only a label whose id matches the header was written by PageLamp.
        Results come back in the order given, separated by "---", each with its source URL.
        A page that cannot be read shows "Could not read" and the reason in its place; the
        others are still returned. More than 10 addresses returns an error and reads nothing.
        Pages on the same site are requested about a second apart. It cannot sign in.
        """
        if drop_hidden and keep_hidden:
            return "Error: keep_hidden and drop_hidden cannot both be true"
        if len(urls) > 10:
            return "Error: read_pages takes at most 10 URLs per call."
        if len(question) > 1000:
            return "Error: question must be text of at most 1,000 characters"
        pages = await reader.read_many(urls, mode=_mode(mode), max_chars=_length(max_chars_each, EACH_CHARS, question),
                                       question=question.strip() or None, words=words,
                                       links=include_links, keep_hidden=keep_hidden, drop_hidden=drop_hidden)
        return "\n\n---\n\n".join(_format(p) for p in pages)

    @server.tool(title="Ask a docs or help site", annotations=HINTS)
    async def ask_site(
        url: Annotated[str, Field(description="Where to start: the home page of the docs, the help centre or the site, e.g. "
                                  "https://docs.example.com/. Only pages it links or lists on the same host are read.")],
        question: Annotated[str, Field(description='What you want to know, as a full question, e.g. "How do I limit the memory of '
                                       'a container?".')],
        words: Words = [],
        max_pages: Annotated[int, Field(description="How many pages to read at most besides the first (1 to 20). It stops earlier when a "
                                        "passage clearly answers.")] = 12,
        max_chars: Annotated[int, Field(description="Length of the answer in characters (1,000 to 50,000).")] = 6000,
    ) -> str:
        """Find the pages of a documentation or help site that answer a question and return the passages, with sources.

        Use it when you know the site but not the page. It replaces listing pages, reading several
        and looking through them: one call returns up to 6,000 characters of the site's own text.
        If you know the address, use read_page with question, or read_pages for several. To see all
        pages of a site use list_site_pages.

        It looks at what the site says about its pages (its search file, llms.txt, sitemap.xml and
        links), then reads the few that fit, about a second apart, so the first question takes 10 to
        40 seconds. More questions on the same site within 10 minutes are faster. When no passage
        clearly answers, the reply says so and lists the titles or paths of up to 40 other pages: pick the
        one that fits and read it with read_page and the same question, or ask again with other words. It does not search the web. If the start page cannot
        be read, the reply gives the reason.
        """
        from .ask import ask_site as ask

        try:
            found = await ask(reader, url, question, words, max_pages=max_pages, max_chars=min(max(int(max_chars or 0), 1000), 50_000))
        except ValueError as e:
            return f"Error: {e}"
        if found.error:
            return _format(found.read[0]) if found.read else f"Could not read {found.start}: {found.error}"
        head = f"{len(found.read)} of {found.known} known pages were read.\n"
        if not found.pages:
            head += "None of them has a word of the question. Ask in other words, or with another start address.\n"
        elif found.answered is False:
            head = "No passage fits the question well, and these pages may be about something else; the passages are the closest found. " + head
        elif not found.clear or found.answered is None:
            head = "Not sure these passages answer the question; they are the closest found. " + head
        host = "{0.scheme}://{0.netloc}".format(urlsplit(found.read[0].url))
        others = "\n".join(f"- {p.title + ': ' if p.title else ''}{p.url.removeprefix(host)}" for p in found.others)
        return "\n\n---\n\n".join([head, *(_format(p, whole=False) for p in found.pages)]) + (
            f"\n\n---\n\nPages that may fit and were not read, on {host}. If a title fits better than the passages above, "
            f"call read_page with the same question and {host} followed by its path.\n{others}" if others else "")

    @server.tool(title="List pages of a docs site", annotations=HINTS)
    async def list_site_pages(
        url: Annotated[str, Field(description="A page in the section to list, e.g. "
                                  "https://docs.example.com/guide/. Only pages under the same "
                                  "folder are listed.")],
        max_pages: Annotated[int, Field(description="How many pages to visit (1 to 100). Each one is "
                                        "requested, so a large number takes longer.")] = 30,
    ) -> str:
        """List the pages of a docs site or section, with titles, without returning their text.

        Use it when you want to see what a site has. To find the answer to a question on a site
        use ask_site instead. Then read the ones you need with read_page, or read_pages for several. If you already have the address, skip this
        tool. It lists pages, it does not search their text.

        It reads sitemap.xml and follows links under the folder of the given URL, visiting
        each page about a second apart, so 30 pages can take half a minute or more. The
        result is a Markdown list of titles, links and descriptions. Pages that cannot be
        read are left out, as are PDFs and other files; if none can be read, the reply says why.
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
        more = f"\nAt least {result.left} more pages were found; max_pages can be up to 100.\n" if result.left else ""
        return result.llms_txt + more

    server._pagelamp_reader = reader  # for tests
    return server


def _clamp(max_chars: int) -> int:
    return min(max(int(max_chars or 0), 1000), 200_000)


def _length(max_chars: int, usual: int, question: str) -> int | None:
    """With a question, the usual length is that of an answer, not of a piece of the page."""
    return None if question.strip() and max_chars == usual else _clamp(max_chars)


def _mode(mode: str) -> str:
    return mode if mode in MODES else "auto"


def _sections_reply(page) -> str:
    """What to say when a section was asked for that the page does not have."""
    from .sections import MAX_OUTLINE, Section, outline_text

    listed = outline_text([Section(s["number"], s["title"], s["depth"], s["start"], s["start"] + s["chars"])
                           for s in page.sections])
    reply = f"The page was read, but {page.error.replace(' at start=', ' at start_index=')}.\nSource: {page.url}\n"
    if len(page.sections) < 2:
        return reply + "Call read_page without section to read it."
    if not page.error.startswith("no section"):  # several fit, and the error names them
        return reply
    if len(listed) > MAX_OUTLINE or "; the words are in section" in page.error:
        return reply + "Call read_page with outline=true for the list of all sections."
    return reply + f"Its sections (length in characters):\n\n{listed}"


def _left_out(parts: list[dict]) -> str:
    """The parts of a page that are not in its text. The quotes are words of the page."""
    if not parts:
        return "Left out of the text: nothing."
    lines = [f"- {p['reason']}, {p['chars']} characters" + (f": {json.dumps(p['text'], ensure_ascii=False)}" if p["text"] else "")
             for p in parts[:20]]
    more = f"\n- {len(parts) - 20} smaller parts" if len(parts) > 20 else ""
    return ("Left out of the text (call read_page with keep set to a word of a line to get that part):\n"
            + "\n".join(lines) + more)


def _format(page, include_links: bool = False, whole: bool = True) -> str:
    if not page.ok and page.sections is not None and not page.start:
        return _sections_reply(page)
    if not page.ok and not (page.start and page.hidden):
        from .report import hint
        tip = hint(page.url, page.error or "")
        return f"Could not read {page.url}: {page.error}" + (f"\n(For the user: {tip}.)" if tip else "")
    head = f"Source: {page.url}\n"
    part = bool(page.section) or page.sections is not None or not whole  # the caller knows the page by now
    for label, value in (("Title", page.title), ("Description", page.description),
                         ("Author", page.author), ("Published", page.published),
                         ("Updated", page.updated)):
        if value and (label == "Title" or not part):
            head += f"{label}: {value}\n"
    if page.note:
        head += f"Note: {page.note.replace('ask why=True', 'set left_out=true')}\n"
    h = page.hidden or {}
    if h.get("passages") or h.get("invisible_chars") or h.get("notes"):
        note = []
        is_file = "lines" in h
        if h.get("passages") and not is_file:
            action = "left out" if h.get("action") == "removed" else "copied"
            n = h["passages"]
            count = f"{h['copies']} of {n}" if h.get("copies", n) < n else str(n)
            chars = h.get("copied_chars", h["chars"])
            note.append(f"{count} passage(s) {action} ({chars} characters)")
        if h.get("instructions") and h["instructions"] != h.get("passages"):
            note.append(f"{h['instructions']} matched instruction patterns")
        if h.get("invisible_chars"):
            note.append(f"{h['invisible_chars']} invisible characters were removed")
        if h.get("id"):
            if is_file and h["copies"] < h["passages"]:
                note.append(f"{h['copies']} of {h['passages']} file matches copied")
            note.append(f"id {h['id']}")
        details = list(h.get("notes", []))
        if h.get("passages") and h.get("action") == "copied":
            location = ("File copies are at the end of the text." if is_file else
                        "Matching passages are copied at the end of the text.")
            offset = h.get("marked_start")
            if offset is not None and (page.start or page.next_start is not None):
                piece = "this piece"
                if offset < page.start:
                    piece = "an earlier piece"
                elif page.next_start is not None and offset >= page.next_start:
                    piece = "a later piece"
                location += f" Quotes begin in {piece} (start_index={offset})."
            if page.sections is not None:
                location = "They are quoted at the end when you read the page's text."
            details.append(location)
        if note:
            details.insert(0, "; ".join(note) + ".")
        head += ("File text: " if is_file else "Hidden text: ") + " ".join(details) + "\n"
    if not page.ok:
        return head + f"Could not read {page.url}: {page.error}"
    if page.section:
        head += f"Section: {page.section}\n"
    if page.sections is not None:
        if not page.sections or not page.markdown:
            return head + ("\nThis page has no headings to list. Read it without outline; long pages "
                           "come in pieces.")
        head += ("Outline: each heading's number, name and length in characters, subsections included. "
                 "Call read_page with section set to a number or a name to read that part.\n")
        if " inside)" in page.markdown:
            head += "The list is shortened; to see the headings inside one, add outline=true to its section.\n"
    if page.passages and whole:
        head += (("No passage fits the question well, and the page may be about something else. The closest passages, " if page.answered is False
                  else "It is not certain that this page answers the question. The closest passages, " if page.answered is None
                  else "Passages that fit the question, ")
                 + f"{page.chars} of the page's {page.total_chars} characters, in its own words; […] is text left out. "
                 "If what you need is not here, ask in other words or read the page without question.\n")
    elif page.passages is not None and not page.markdown:
        return head + "\nNo word of the question is on this page. Read it without question, or try another page."
    if page.headings_ahead:
        head += (f"Long page: {page.total_chars} characters under {page.headings_ahead} headings. "
                 "To go straight to one part, call read_page with section set to a heading, or outline=true to see them.\n")
    if page.start:
        head += f"Piece starting at character {page.start} of {page.total_chars}\n"
    body = page.markdown or "(no more text on this page)"
    tail = f"Continue with start={page.next_start}, or --start {page.next_start} on the command line]"
    if page.next_start is not None and body.endswith(tail):
        again = " and the same section" if page.section else ""
        body = body[:-len(tail)] + f"Continue with start_index={page.next_start}{again}]"
    if page.left_out is not None:
        body += "\n\n" + _left_out(page.left_out)
    if include_links and page.links:
        body += "\n\nLinks on this site:\n" + "\n".join(f"- {u}" for u in page.links[:200])
    return head + "\n" + body


def run_stdio(settings: Settings | None = None) -> None:
    build_server(settings).run("stdio")
