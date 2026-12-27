"""Fetch a web page and turn it into clean Markdown.

The plan for every page:
1. Check robots.txt (unless told not to). A disallowed page is not fetched.
2. Fetch it with a plain HTTP request. No browser, almost no CPU.
3. Only if that comes back empty or as a JavaScript shell, open headless
   Chromium. At most two browser pages run at once, and the browser closes
   after a few idle minutes.
4. If the site answers with a "prove you are human" page, stop and say so.
   PageLamp never tries to get past those checks.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
import ssl
import time
import urllib.robotparser
from collections import Counter, OrderedDict
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from urllib.parse import urlsplit

import certifi
import httpcore
import httpx

# Crawl4AI prints a banner about its cloud service on import unless this is set.
os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")

from crawl4ai import (  # noqa: E402
    AsyncWebCrawler,
    BrowserConfig,
    CacheMode,
    CrawlerRunConfig,
    DefaultMarkdownGenerator,
    HTTPCrawlerConfig,
    PruningContentFilterLXML,
)
from crawl4ai.async_crawler_strategy import AsyncHTTPCrawlerStrategy  # noqa: E402

from . import __version__  # noqa: E402
from . import regions  # noqa: E402
from .codeblocks import mark_code, unmark_code  # noqa: E402
from .formats import convert, decode, kind_of  # noqa: E402
from .headings import restore_headings  # noqa: E402
from .hidden import (SKIPPED, VISIBILITY_JS, copy_label, description_invisibles,  # noqa: E402
                     document_passages, drop_hidden_html, looks_like_instruction,
                     render_file, render_passages, strip_invisible, summary)
from .rescue import lost_main, missing_blocks  # noqa: E402

logging.getLogger("crawl4ai").setLevel(logging.ERROR)
logging.getLogger("httpx").setLevel(logging.WARNING)

MODES = ("auto", "http", "browser")
PRODUCT_TOKEN = "PageLamp"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    f"(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 {PRODUCT_TOKEN}/{__version__} "
    "(+https://github.com/smalllampstudio/pagelamp)"
)

MAX_BYTES = 25_000_000  # refuse downloads larger than this
ROBOTS_TTL = 3600  # seconds a robots.txt answer is kept
MAX_CACHED_SITES = 2048
CACHE_PAGES = 128
MIN_CHARS = 400  # below this, auto mode tries the browser unless the page looks complete
NO_BROWSER = "this page needs the headless browser; run `pagelamp setup` once"
MAX_ROBOTS_BYTES = 512_000
MAX_LINKS = 500
CHALLENGE_HINTS = re.compile(
    r"just a moment\.\.\.|checking your browser|verify you are human|"
    r"are you a robot|captcha|attention required|"
    r"enable javascript and cookies to continue",
    re.I,
)
# Sites (SEC.gov, for one) that serve readers who give a name and contact address.
DECLARE_HINTS = re.compile(r"undeclared automated tool|declare your traffic", re.I)
_BLOCKED = "pagelamp: private network address"
FAKE_IP_RANGE = ipaddress.ip_network("198.18.0.0/15")
PRIVATE_ERROR = "this address (or a redirect from it) is on a private network; it is not allowed here"
FAKE_IP_ERROR = ("this name resolves to 198.18.x.x, which is what proxy apps in fake-IP mode "
                 "(Clash, Surge, sing-box) return; start PageLamp with --allow-fake-ip "
                 "(or PAGELAMP_ALLOW_FAKE_IP=1) to read through the proxy")
HTML_ACCEPT = "text/html;q=0.9,application/xhtml+xml;q=0.9,application/pdf;q=0.8,*/*;q=0.5"
JS_SHELL_HINTS = re.compile(r"enable javascript|please turn on javascript|requires javascript", re.I)


@dataclass
class Page:
    url: str
    ok: bool
    markdown: str = ""
    title: str = ""
    mode: str = ""
    status: int | None = None
    chars: int = 0
    truncated: bool = False
    error: str | None = None
    links: list[str] = field(default_factory=list)  # same-site links found on the page
    description: str = ""
    author: str = ""
    published: str = ""  # YYYY-MM-DD, only when the page states it
    updated: str = ""  # day of the last change, when the page states it
    site_name: str = ""
    language: str = ""
    start: int = 0  # where this piece of the Markdown begins (see read(start=...))
    total_chars: int = 0  # length of the whole Markdown before start and max_chars
    next_start: int | None = None  # pass as start= to read the rest of a cut page
    note: str = ""  # something the reader should know although the page was read

    section: str = ""  # the heading this text is under, with its parents, when one was asked for
    sections: list[dict] | None = None  # the page's headings, when an outline was asked for

    # Set while reading a page with little text, see short_page_kind(). Not part of the result.
    short_kind = "unsure"

    # The site made this Markdown from the whole page, see converted_with_menus(). Not part of the result.
    with_menus = False
    # The text is the document a docs site marks in its HTML, see docs_markdown(). Not part of the result.
    whole_document = False

    # How many headings a page has that was cut before its end. Not part of the result.
    headings_ahead = 0

    # Hidden matches, action, counts and bounded samples. None for unchecked reads.
    hidden: dict | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        if self.sections is None:
            del d["sections"]
        if not self.section:
            del d["section"]
        return d


@dataclass
class Settings:
    max_browser_pages: int = 2
    max_concurrent: int = 4  # pages being read at the same time, all sites together
    browser_idle_seconds: int = 300
    per_host_delay: float = 1.0  # seconds between two requests to the same site
    respect_robots: bool = True
    # Off by default: an AI agent or a web request choosing the URL must not be able
    # to reach this machine, the local network or cloud metadata addresses.
    allow_private_hosts: bool = False
    # Proxy apps in "fake IP" mode (Clash, Surge, sing-box) answer every DNS query with
    # 198.18.x.x. Turn this on to read pages through such a proxy; the proxy then decides
    # where a name goes, so a name that points at a private address is no longer caught.
    allow_fake_ip: bool = field(default_factory=lambda: os.environ.get("PAGELAMP_ALLOW_FAKE_IP") == "1")
    user_agent: str = USER_AGENT
    cache_seconds: int = 600  # a page read again within this time comes from memory; 0 = off

    def __post_init__(self) -> None:
        if self.max_browser_pages < 1 or self.max_concurrent < 1:
            raise ValueError("max_browser_pages and max_concurrent must be at least 1")
        if self.per_host_delay < 0 or self.browser_idle_seconds < 1:
            raise ValueError("per_host_delay must be 0 or more and browser_idle_seconds at least 1")


_OTHER_SCHEMES = ("file", "ftp", "data", "javascript", "about", "blob", "chrome", "view-source", "mailto")


def _normalise(url: str) -> str:
    """Add https:// when missing; refuse anything that is not an http(s) address."""
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        scheme = re.match(r"^([a-z][a-z0-9+.-]*):", url, re.I)
        if "://" in url or (scheme and scheme.group(1).lower() in _OTHER_SCHEMES):
            raise ValueError("only http:// and https:// addresses can be read")
        url = "https://" + url
    parts = urlsplit(url)
    if not parts.hostname:
        raise ValueError("this is not a web address")
    try:
        parts.port
    except ValueError:
        raise ValueError("the port number in this address is not valid") from None
    return url


def looks_like_challenge(markdown: str, status: int | None = None) -> bool:
    """A short page that asks the reader to prove they are human."""
    return len(markdown) < 3000 and bool(CHALLENGE_HINTS.search(markdown))


@dataclass(frozen=True)
class Want:
    """What the caller asked for, besides the URL."""
    raw: bool = False  # keep menus, footers and sidebars
    selector: str | None = None  # CSS selector: only this part of the page
    wait_for: str | None = None  # browser: CSS selector to wait for before reading
    keep_hidden: bool = False  # bypass checks
    drop_hidden: bool = False  # omit matches instead of quoting them

    def __post_init__(self):
        if self.keep_hidden and self.drop_hidden:
            raise ValueError("keep_hidden and drop_hidden cannot both be true")


# Crawl4AI shares its hooks between concurrent reads. Only explicit removal
# needs a measurement after the browser has removed overlays.
_drop_snapshot: ContextVar[list[str] | None] = ContextVar("drop_snapshot", default=None)


async def _capture_clean_page(page, **kwargs):
    target = _drop_snapshot.get()
    if target is not None:
        try:
            target.append(await page.evaluate("() => {" + VISIBILITY_JS + "}"))
        except Exception:
            pass  # The reader reports a skipped check and uses the original result.


SHORT_AFTER_CLEANUP = 1500  # characters; longer browser results are never read again


def _body_chars(page: Page) -> int:
    """Length of the Markdown without the appended hidden-text copies."""
    end = page.markdown.find(copy_label(page.hidden)) if (page.hidden or {}).get("id") else -1
    return end if end >= 0 else len(page.markdown)


class _InlineTags(frozenset):
    """The tags that belong to the sentence around them. Custom elements such as <emu-xref> do
    too: Crawl4AI does not know them and would cut the words inside out of the sentence."""

    def __contains__(self, tag) -> bool:
        return super().__contains__(tag) or (isinstance(tag, str) and "-" in tag)


def _content_filter() -> PruningContentFilterLXML:
    f = PruningContentFilterLXML(threshold=0.45, threshold_type="dynamic")
    f.inline_tags = _InlineTags(f.inline_tags)
    return f


def _run_config(timeout: int, browser: bool, raw: bool = False,
                base_url: str | None = None, want: Want | None = None) -> CrawlerRunConfig:
    want = want or Want(raw=raw)
    raw = want.raw or bool(want.selector)
    extra = {"wait_until": "load", "delay_before_return_html": 2.0} if browser else {}
    if browser and want.wait_for:
        extra["wait_for"] = "css:" + want.wait_for
    if want.selector:
        extra["css_selector"] = want.selector
    if browser and (not raw or not (want.keep_hidden or want.drop_hidden)):
        extra["js_code"] = VISIBILITY_JS  # also the page as it was before overlay cleanup
    return CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        markdown_generator=DefaultMarkdownGenerator(
            content_filter=_content_filter(),
            options={"ignore_images": True, "body_width": 0},
        ),
        # --full-page keeps menus, footers and sidebars
        excluded_tags=(["script", "style", "noscript"] if raw else
                       ["nav", "footer", "aside", "form", "script", "style", "noscript"]),
        remove_overlay_elements=True,
        page_timeout=timeout * 1000,
        base_url=base_url,  # links in HTML we fetched ourselves resolve against the page URL
        verbose=False,
        **extra,
    )


_STATUS_IN_ERROR = re.compile(r"HTTP (\d{3})")


def _short_error(e: Exception) -> str:
    """Crawl4AI errors carry a code listing; keep the line that says what happened."""
    text = str(e)
    if "anti-bot" in text.lower():  # Crawl4AI's own wording, plus internal detection details
        return ("the site asked for a human check (CAPTCHA or bot challenge); "
                "PageLamp does not get around these")
    m = _STATUS_IN_ERROR.search(text)
    if m:
        return f"HTTP {m.group(1)}"
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Error:"):
            return line[6:].strip()[:300]
    return text.strip().splitlines()[0][:300] if text.strip() else type(e).__name__


def error_status(error: str | None) -> int | None:
    m = _STATUS_IN_ERROR.search(error or "")
    return int(m.group(1)) if m else None


def _declared_charset(ctype: str) -> str | None:
    m = re.search(r"charset=([\w.:-]+)", ctype or "")
    return m.group(1).strip("'\"") if m else None


def file_page(url: str, body: bytes, kind: str, charset: str | None = None) -> Page:
    """A Page for anything that is not an HTML page (PDF, Office, EPUB, JSON, CSV, feeds, text)."""
    if kind == "pdf":
        return _pdf_page(url, body, 200)
    if kind.startswith("unsupported:"):
        return Page(url=url, ok=False, mode="file",
                    error=f"{kind.split(':', 1)[1]} files are not supported; save as the newer format")
    if kind == "binary":
        return Page(url=url, ok=False, mode="file", error="this is not a page or a document PageLamp can read")
    try:
        text, title = convert(kind, body, charset)
    except Exception as e:
        return Page(url=url, ok=False, mode=kind, error=f"could not read the {kind} file: {e}"[:300])
    text = text.strip()
    if kind == "markdown":
        title = title or _markdown_title(text)
    return Page(url=url, ok=bool(text), mode=kind, markdown=text, title=title, chars=len(text),
                error=None if text else f"the {kind} file has no text")


def _pdf_page(url: str, body: bytes, status: int) -> Page:
    """Text of a PDF, page by page."""
    import io

    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(body))
        parts = []
        for i, pg in enumerate(reader.pages, 1):
            text = (pg.extract_text() or "").strip()
            if text:
                parts.append(f"<!-- page {i} -->\n{text}")
        title = ((reader.metadata or {}).get("/Title") or "").strip() if reader.metadata else ""
    except Exception as e:
        return Page(url=url, ok=False, mode="pdf", status=status, error=f"could not read the PDF: {e}"[:300])
    text = "\n\n".join(parts)
    if not text:
        return Page(url=url, ok=False, mode="pdf", status=status,
                    error="the PDF has no text layer (it may be scanned images)")
    return Page(url=url, ok=True, mode="pdf", status=status, title=title, markdown=text, chars=len(text))


def _site_key(parts) -> tuple[str, int | None]:
    default = {"http": 80, "https": 443}.get(parts.scheme)
    try:
        port = parts.port
    except ValueError:
        port = None
    return (parts.hostname or "").lower(), (None if port == default else port)


def same_site_links(html: str, base_url: str) -> list[str]:
    """Links on the page (menus included) that stay on the same host, at most MAX_LINKS."""
    import lxml.html

    if not html.strip():
        return []
    try:
        hrefs = lxml.html.fromstring(html).xpath("//a/@href")
    except Exception:
        return []
    return _on_same_site(hrefs, base_url)


_MD_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,}).*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)", re.M | re.S)
_MD_CODE = re.compile(r"(?<!`)(`+)(?!`)[^\n]*?(?<!`)\1(?!`)")
_MD_IMAGE = re.compile(r"!\[[^\]\n]*\]\([^)\n]*\)")
_MD_LINK = re.compile(r"\]\(\s*<?((?:[^\s()<>]|\([^\s()<>]*\))+)|^ {0,3}\[[^\]\n]+\]:\s*<?([^\s>]+)"
                      r"|<(https?://[^\s<>]+)>", re.M)


def markdown_links(text: str, base_url: str) -> list[str]:
    """same_site_links() for a page the site sent as Markdown. Links inside code are left out."""
    from html import unescape

    for pattern in (_MD_FENCE, _MD_CODE, _MD_IMAGE):
        text = pattern.sub("", text)
    found = (next(filter(None, groups)) for groups in _MD_LINK.findall(text))
    return _on_same_site((re.sub(r"\\([_*()~&#-])", r"\1", unescape(href)) for href in found), base_url)


def _on_same_site(hrefs, base_url: str) -> list[str]:
    from urllib.parse import urljoin

    site = _site_key(urlsplit(base_url))
    out: dict[str, None] = {}
    for href in hrefs:
        try:
            url = urljoin(base_url, str(href).strip()).split("#")[0]
            parts = urlsplit(url)
        except ValueError:
            continue  # "http://[broken"
        if parts.scheme in ("http", "https") and _site_key(parts) == site:
            out[url] = None
            if len(out) >= MAX_LINKS:
                break
    return list(out)


def converted_with_menus(headers, text: str) -> bool:
    """Markdown the host made from the whole web page, menus included.

    Read the Docs does this for every project it hosts. In the HTML of the same page the
    menus can be told from the text, see docs_markdown().
    """
    return "x-rtd-project" in headers or text.lstrip().startswith("[Skip to ")


# Sphinx themes mark the document with role="main"; MkDocs has one <article>.
_DOCS_REGIONS = ('[role="main"] article', '[role="main"]', "main article", "article", "main")
# The link to itself that a docs generator puts on every heading: Sphinx and MkDocs, Docusaurus, VitePress, Starlight, Docsy.
_HEADING_LINKS = ("headerlink", "hash-link", "header-anchor", "sl-anchor-link", "td-heading-self-link")
_HEADING_LINK = re.compile(rf"""<a [^>]*class=["']?(?:[^"'>]*\s)?(?:{"|".join(_HEADING_LINKS)})(?=["'\s>])""")
_NOT_DOCUMENT = ("nav,footer,form,button,script,style,noscript,template,.viewcode-link,"
                 ".theme-doc-toc-mobile,.theme-doc-footer,.theme-doc-breadcrumbs,.md-source-file,.md-content__button,"
                 + ",".join("." + name for name in _HEADING_LINKS))


def docs_markdown(html: str, url: str, known: bool = True) -> str:
    """The whole document of a docs page, without the menus around it; "" when it is not marked.

    With known=False it is not sure that this is a docs page: then its headings must say so.

    The article extractor is made for news pages and leaves out sections of a manual."""
    import lxml.html

    if not known and len(_HEADING_LINK.findall(html)) < 2:
        return ""
    try:
        doc = lxml.html.fromstring(_fix_code_lines(mark_code(html)))
        for selector in _DOCS_REGIONS:
            hits = doc.cssselect(selector)
            if len(hits) == 1 and hits[0].xpath(".//h1"):
                break
        else:
            return ""
        region = hits[0]
        _name_tabs(region)
        for el in region.cssselect(_NOT_DOCUMENT):
            if el.getparent() is not None:
                el.drop_tree()
        region.make_links_absolute(url, handle_failures="ignore")
        for link in region.iter("a"):
            link.attrib.pop("title", None)  # it says what the link text says
        for el in region.cssselect("abbr, dt em, em.sig-param"):  # a footnote for every "UI"; f(_name=None_ , _size=1_)
            el.drop_tag()
        for formula in region.cssselect("img.math"):
            formula.tag, formula.text = "span", formula.get("alt")
        square_tables(region)
        blocks = []
        for pre in list(region.iter("pre")):
            if any(el.tag in ("pre", "table") for el in pre.iterancestors()):
                continue
            code, tail = pre.find("code"), pre.tail
            name = re.fullmatch(r"language-(\S+)", (code.get("class") if code is not None else "") or "")
            blocks.append((name[1] if name else "", unmark_code(pre.text_content()).strip("\n")))
            pre.clear()
            pre.tag, pre.tail, pre.text = "p", tail, f"\U00010103{len(blocks) - 1}\U00010103"
        text = html_to_markdown(lxml.html.tostring(region, encoding="unicode", with_tail=False))
        text = tidy_markdown(_CODE_MARKS.sub("", text))  # before the code comes back: that stays exact
        return _CODE_PLACE.sub(lambda m: _fenced(m[1], *blocks[int(m[2])]), text)
    except Exception:
        return ""


def _name_tabs(region) -> None:
    """Put the label of a tab above the text it opens."""
    panels = {el.get("id"): el for el in region.xpath(".//*[@id]")}
    for tab in region.xpath(".//button[@role='tab']"):
        label = " ".join(tab.text_content().split())
        panel = panels.get(tab.get("aria-controls"))
        if panel is None or not label:
            tab.tag = "p"
            continue
        name = panel.makeelement("p")
        strong = name.makeelement("strong")
        strong.text = label
        name.append(strong)
        name.tail, panel.text = panel.text, None
        panel.insert(0, name)


_CODE_MARKS = re.compile("[\U00010100-\U00010102\U00010104-\U0001013f]")  # what mark_code() left in the text
_CODE_PLACE = re.compile("^([^\n\U00010103]*)\U00010103(\\d+)\U00010103", re.M)


def _fenced(lead: str, language: str, code: str) -> str:
    """A code block at its place in the text: under a list item it is indented like the item."""
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`{3,}", code)), default=0))
    indent = re.sub(r"[^\s>]", " ", lead)
    lines = [fence + language, *code.split("\n"), fence]
    return lead + "\n".join([lines[0], *((indent + line).rstrip() for line in lines[1:])])


def is_private_ip(addr: str, fake_ip_ok: bool = False) -> bool:
    """True for loopback, private, link-local, shared, reserved and multicast addresses.

    198.18.0.0/15 counts as private too, unless fake_ip_ok is set (see Settings.allow_fake_ip).
    """
    ip = ipaddress.ip_address(addr.split("%")[0])
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip in FAKE_IP_RANGE and fake_ip_ok:
        # Proxy apps in "fake IP" mode (Clash, Surge, sing-box) answer every DNS query
        # with an address from this range and route by name. Only allowed on request,
        # because the proxy then decides where traffic goes, private addresses included.
        return False
    return not ip.is_global or ip.is_multicast


async def _resolve(host: str, port: int | None = None) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


async def is_private_host(url: str, fake_ip_ok: bool = False) -> bool:
    """True if the URL points at this machine or a private network, or does not resolve."""
    try:
        addrs = await _resolve(urlsplit(url).hostname or "")
    except (OSError, UnicodeError):
        return True
    return not addrs or any(is_private_ip(a, fake_ip_ok) for a in addrs)


async def _resolves(url: str) -> bool:
    try:
        return bool(await _resolve(urlsplit(url).hostname or ""))
    except (OSError, UnicodeError):
        return False


async def only_fake_ips(url: str) -> bool:
    """True when every address of the host is in the proxy fake-IP range."""
    try:
        addrs = await _resolve(urlsplit(url).hostname or "")
    except (OSError, UnicodeError):
        return False
    def fake(a: str) -> bool:
        ip = ipaddress.ip_address(a.split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return ip in FAKE_IP_RANGE

    return bool(addrs) and all(fake(a) for a in addrs)


class _PublicOnlyBackend(httpcore.AsyncNetworkBackend):
    """Connects only to public addresses.

    The address is checked at the moment of connecting, for the first request and
    for every redirect, and the connection goes to the address that was checked.
    A DNS answer that changes between a check and the connection therefore cannot
    send the request to a private address.
    """

    def __init__(self, fake_ip_ok: bool = False) -> None:
        self._inner = httpcore.AnyIOBackend()
        self._fake_ip_ok = fake_ip_ok

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addrs = await _resolve(host, port)
        except (OSError, UnicodeError) as e:
            raise httpcore.ConnectError(f"could not find the host {host}") from e
        if not addrs:
            raise httpcore.ConnectError(f"could not find the host {host}")
        if any(is_private_ip(a, self._fake_ip_ok) for a in addrs):
            raise httpcore.ConnectError(_BLOCKED)
        last: Exception | None = None
        for addr in addrs:
            try:
                return await self._inner.connect_tcp(addr, port, timeout=timeout,
                                                     local_address=local_address,
                                                     socket_options=socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as e:
                last = e
        raise last  # type: ignore[misc]

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError(_BLOCKED)

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


async def request_allowed(url: str, fake_ip_ok: bool = False) -> bool:
    """For the browser: may a page load this URL (itself, a redirect or a subresource)?"""
    parts = urlsplit(url)
    if parts.scheme in ("data", "blob", "about"):
        return True
    if parts.scheme not in ("http", "https", "ws", "wss"):
        return False
    host = parts.hostname or ""
    try:
        ipaddress.ip_address(host)
        return not is_private_ip(host, fake_ip_ok)
    except ValueError:
        pass
    return not await is_private_host(url, fake_ip_ok)


class _Blocked(Exception):
    pass


_LINE_CLASSES = {"line", "token-line", "code-line", "ec-line", "cm-line", "highlight-line"}


def _fix_code_lines(html: str) -> str:
    """Highlighters (Shiki, Prism, Expressive Code) put each code line in its own
    element with no newline between them; extractors then glue the lines together.
    Put the newlines back before extracting."""
    if "<pre" not in html:
        return html
    import lxml.html

    try:
        doc = lxml.html.fromstring(html)
    except Exception:
        return html
    changed = False
    for pre in doc.iter("pre"):
        for el in pre.iter():
            if el is pre:
                continue
            if el.tag == "br":
                el.tail = "\n" + (el.tail or "")
                changed = True
            elif _LINE_CLASSES & set((el.get("class") or "").split()):
                if not (el.tail or "").startswith("\n"):
                    el.tail = "\n" + (el.tail or "")
                    changed = True
    if not changed:
        return html
    return lxml.html.tostring(doc, encoding="unicode")


def html_to_markdown(html: str) -> str:
    """Plain HTML-to-Markdown, for HTML that is all content (Word files, EPUB chapters)."""
    from crawl4ai.html2text import HTML2Text

    h = HTML2Text()
    h.body_width = 0
    h.ignore_images = True
    text = h.handle(html)
    text = text.replace(_TABLE_START, "")
    if _CELL_LINE in text:  # one <br> between two lines of a cell, none at its ends
        text = re.sub(rf"(?<!\\)\|[ {_CELL_LINE}]*{_CELL_LINE}[ {_CELL_LINE}]*", "| ", text)
        text = re.sub(rf"[ {_CELL_LINE}]*{_CELL_LINE}[ {_CELL_LINE}]*\|", " |", text)
        text = re.sub(rf"[ {_CELL_LINE}]*{_CELL_LINE}[ {_CELL_LINE}]*", "<br>", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_CELL_LINE, _TABLE_START = "\U0001013e", "\U0001013f"  # written as <br> and as nothing by html_to_markdown()
_LINES = ("p", "div", "li", "ul", "ol", "dl", "dt", "dd", "blockquote", "section", "figure", "figcaption",
          "h1", "h2", "h3", "h4", "h5", "h6")


def square_tables(root) -> None:
    """Prepare tables for Markdown, where a row is one line and every row has the same columns.

    A merged cell keeps its text in its first column, the columns it covers stay empty.
    Lines, lists and code inside a cell are kept apart with <br>."""
    for table in list(root.iter("table")):
        if table.getparent() is None:
            continue
        if table.find(".//table") is not None and not _unpack(table):
            continue  # it only placed other things
        rows = []
        for row in _rows(table):
            cells = [c for c in row if c.tag in ("td", "th")]
            if cells:
                rows.append((row, cells))
            else:
                row.drop_tree()
        spans = [[(_span(c, "colspan"), _span(c, "rowspan")) for c in cells] for _, cells in rows]
        # colspan="99" means "the whole row"
        width = max((sum(wide if wide <= 20 else 1 for wide, _ in row) for row in spans), default=0)
        below: dict[int, int] = {}  # column -> rows still covered by a cell above
        for (row, cells), sizes in zip(rows, spans):
            column = 0
            for cell, (wide, high) in zip(cells, sizes):
                while below.get(column):
                    below[column] -= 1
                    cell.addprevious(cell.makeelement(cell.tag))
                    column += 1
                for n in range(min(wide, width)):
                    if high > 1:
                        below[column] = high - 1
                    if n:
                        cell.addnext(cell.makeelement(cell.tag))
                    column += 1
                _on_one_row(cell)
            while below.get(column):
                below[column] -= 1
                row.append(row.makeelement("td"))
                column += 1
        start = table.makeelement("p")  # keeps it apart from a table right above it
        start.text = _TABLE_START
        table.addprevious(start)


def _rows(table) -> list:
    return table.xpath("./tr | ./thead/tr | ./tbody/tr | ./tfoot/tr")


def _unpack(table) -> bool:
    """Handle a table with tables in its cells. False: it had one row or one column and only
    placed its contents, which now stand below each other. True: it is still a table, and the
    tables inside are lines in their cells, with " · " between the columns."""
    rows = [[c for c in row if c.tag in ("td", "th")] for row in _rows(table)]
    rows = [cells for cells in rows if cells]
    if len(rows) < 2 or all(len(cells) == 1 for cells in rows):
        for el in [table, *table.xpath("./thead | ./tbody | ./tfoot"), *_rows(table)]:
            el.tag = "div"
        for cells in rows:
            for cell in cells:
                cell.tag = "div"
        return False
    for inner in table.findall(".//table"):
        for row in _rows(inner):
            cells = [c for c in row if c.tag in ("td", "th")]
            for n, cell in enumerate(cells):
                cell.tag = "span"
                if n and cell.text_content().strip():
                    cell.text = " · " + (cell.text or "")
                for el in cell.iter("p", "div"):
                    el.tag = "span"
                    el.tail = " " + (el.tail or "")
            row.tag = "div"
        for el in [inner, *inner.xpath("./thead | ./tbody | ./tfoot")]:
            el.tag = "div"
    return True


def _span(cell, name: str) -> int:
    value = cell.attrib.pop(name, "1").strip()
    return max(int(value[:5]), 1) if value.isdecimal() else 1


def _on_one_row(cell) -> None:
    for pre in cell.findall(".//pre"):
        lines = [line for line in pre.text_content().split("\n") if line.strip()]
        tail = pre.tail
        pre.clear()
        pre.tag, pre.tail = "div", tail
        for line in lines:
            code = pre.makeelement("code")
            code.text, code.tail = line, _CELL_LINE
            pre.append(code)
    for el in list(cell.iter()):
        if el.tag == "br":
            el.tag, el.text = "span", _CELL_LINE
        elif el.tag in _LINES:
            el.tag = "span"
            el.text = _CELL_LINE + (el.text or "")
            el.tail = _CELL_LINE + (el.tail or "")
    for link in cell.iter("a"):
        if "|" in (link.get("href") or ""):
            link.set("href", link.get("href").replace("|", "%7C"))
    for el in cell.iter():  # a bar in the text does not end the column
        if isinstance(el.tag, str):
            el.text = el.text and el.text.replace("|", "\\|")
        if el is not cell:
            el.tail = el.tail and el.tail.replace("|", "\\|")


_SKIP_LINK = re.compile(r"^\s*\[\s*_?skip (?:to|navigation)[^\]]*\]\([^)]*\)\s*\n?", re.I | re.M)


def tidy_markdown(text: str) -> str:
    """Drop 'Skip to content' links and runs of blank lines."""
    text = _SKIP_LINK.sub("", text)
    text = re.sub(r"\[([^\]]*)\]\((?:javascript:|#)[^)]*\)", r"\1", text)  # links that go nowhere
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_CONSENT = re.compile(r"cookie|consent|gdpr|onetrust|cookiebot|cc-window", re.I)
# The element's own id/class must name a banner: "cookie-banner", "consent-notice",
# "onetrust-consent-sdk", "CybotCookiebotDialog", "gdpr-popup". A "cookie-policy" section
# or a "trusted-partners" list does not match.
_CONSENT_MARKER = re.compile(
    r"(?:^|[\s_-])(?:cookie|cookies|consent|gdpr)[\s_-]?"
    r"(?:banner|notice|bar|popup|pop-up|dialog|modal|overlay|wall|message|prompt|sdk|container)"
    r"(?:$|[\s_-])|onetrust|cookiebot|cc-window|cookieconsent", re.I)


def _prepare_html(html: str, keep_all: bool, keep_hidden: bool = False, *, browser: bool = False,
                  selector=None, drop_hidden: bool = False) -> tuple[str, str, list[dict] | None, list[str]]:
    """Collect matches and prepare separate article and Markdown inputs."""
    found = None
    notes = []
    if not keep_hidden:
        try:
            html, found = drop_hidden_html(html, browser=browser, notes=notes, selector=selector,
                                           remove=drop_hidden, protect_content=True)
        except Exception:
            found, notes = [], [SKIPPED]
    if not keep_all:
        html = drop_consent_banners(html)
    return html, _fix_code_lines(html), found, notes


def drop_consent_banners(html: str) -> str:
    """Remove cookie and consent banners, which otherwise open many pages' Markdown."""
    if not _CONSENT.search(html):
        return html
    import lxml.html

    try:
        doc = lxml.html.fromstring(html)
    except Exception:
        return html
    removed = False
    for el in list(doc.iter()):
        if not isinstance(el.tag, str) or el.tag in ("html", "body", "main", "article"):
            continue
        marker = " ".join(filter(None, (el.get("id"), el.get("class"), el.get("aria-label"),
                                        el.get("data-module"))))
        if marker and _CONSENT_MARKER.search(marker) and len(el.text_content()) < 3000 \
                and not el.xpath(".//h1|.//article|.//main"):
            parent = el.getparent()
            if parent is not None:
                parent.remove(el)
                removed = True
    return lxml.html.tostring(doc, encoding="unicode") if removed else html


def github_raw_url(url: str) -> str | None:
    """github.com/o/r/blob/ref/path -> raw.githubusercontent.com/o/r/ref/path for text files."""
    m = re.match(r"^https://github\.com/([^/]+)/([^/]+)/blob/(.+)$", url)
    if not m:
        return None
    path = m.group(3).split("#")[0].split("?")[0]
    if re.search(r"\.(png|jpe?g|gif|webp|ico|pdf|zip|gz|mp4|mov|ipynb)$", path, re.I):
        return None
    return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/{path}"


def _selector_matches(html: str, selector: str) -> bool:
    import lxml.html

    try:
        return bool(lxml.html.fromstring(html).cssselect(selector))
    except Exception:
        return False


def page_metadata(html: str, url: str | None = None) -> dict:
    """Description, author, dates, site name and language, when the page states them."""
    out = {"description": "", "author": "", "published": "", "updated": "", "site_name": "", "language": ""}
    if not html.strip():
        return out
    try:
        import trafilatura

        # extensive=False: only dates the page states in its markup, never a guess
        # from a "Copyright 2026" footer.
        meta = trafilatura.extract_metadata(html, default_url=url, extensive=False,
                                            date_config={"extensive_search": False,
                                                         "original_date": True})
        if meta is not None:
            # A wiki page has no single author; trafilatura picks up its "Authority control" box.
            wiki = re.search(r'<meta name="generator" content="MediaWiki', html[:20_000])
            author = "" if wiki else (meta.author or "")
            out.update(description=(meta.description or "")[:500], author=author[:200],
                       published=meta.date or "", site_name=(meta.sitename or "")[:200])
            from .metadata import stated

            facts = stated(html, url, author, out["published"])
            out.update(facts, author="" if wiki else facts["author"][:200])
    except Exception:
        pass
    m = re.search(r"<html[^>]*\slang\s*=\s*[\"']?([A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?)", html[:5000], re.I)
    if m:
        out["language"] = m.group(1)
    return out


# "[edit]" links next to wiki headings (MediaWiki: Wikipedia, Fandom and others). With them
# the extractor treats each heading as a link block and drops every section heading.
_EDIT_LINKS = re.compile(r'<span class="mw-editsection">.*?</span>\s*</span>', re.S)
# Empty anchors inside headings (<h2><span id="x"></span>Title</h2>) hide the heading too.
_EMPTY_ANCHORS = re.compile(r'<(span|a)\s+id="[^"<>]*"\s*>\s*</\1>')


def _infobox_after_intro(html: str) -> str:
    """MediaWiki puts the fact table before the first sentence; read it after the introduction."""
    if "infobox" not in html:
        return html
    import lxml.html

    try:
        doc = lxml.html.fromstring(html)
    except Exception:
        return html
    moved = False
    for box in doc.xpath("//table[contains(concat(' ', normalize-space(@class), ' '), ' infobox ')]"
                         "[not(ancestor::table)]")[:5]:  # real pages have one or two
        last = None  # end of the introduction: the last paragraph before the first heading
        for el in box.itersiblings():
            if el.tag in ("h2", "section") or (el.tag == "div" and "mw-heading" in (el.get("class") or "")):
                break
            if el.tag == "p" and el.text_content().strip():
                last = el
        if last is not None:
            tail, box.tail = box.tail, None
            prev, parent = box.getprevious(), box.getparent()
            if tail and prev is not None:
                prev.tail = (prev.tail or "") + tail
            elif tail:
                parent.text = (parent.text or "") + tail
            last.addnext(box)
            moved = True
    return lxml.html.tostring(doc, encoding="unicode") if moved else html


def extract_main(html: str, url: str | None = None, wide: bool = False) -> str:
    """The page's main content as Markdown, found by trafilatura.

    The strict reading (the default) drops anything doubtful; the wide one keeps it.
    fuller_reading() says which of the two is used. Scores are in benchmarks/RESULTS.md.
    """
    if not html.strip():
        return ""
    import trafilatura

    html = _infobox_after_intro(_EMPTY_ANCHORS.sub("", _EDIT_LINKS.sub("", html)))
    try:
        html = mark_code(html)
    except Exception:
        pass  # the page is then read as it is
    html = _fix_code_lines(html)
    try:
        return unmark_code(trafilatura.extract(
            html, url=url, output_format="markdown", favor_precision=not wide, favor_recall=wide,
            include_links=True, include_tables=True, include_comments=False,
            include_images=False,
        ) or "")
    except Exception:
        return ""


# Characters of paragraph text the wide reading must add before it replaces the strict one:
# about one paragraph. Results hardly change between 100 and 600.
ADDED_PARAGRAPHS = 300
# Share of the strict reading's words that may be missing from the wide one. The two readings
# can pick different parts of a page, and then the wide one is not simply longer.
MISSING_WORDS = 0.02
# Share of the strict reading's paragraphs that the wide one may join to other text.
JOINED_PARAGRAPHS = 0.1
_PARAGRAPH_LINE = 80
_MARKUP = re.compile(r"(?<=\])\((?:[^()\n]|\([^()\n]{0,500}\)){0,2000}\)|<[^<>]{1,2000}>")
_TARGETS = re.compile(r"\]\(<?((?:[^()\s]|\([^()\s]{0,500}\)){1,2000})")
_FENCE = re.compile(r"[ \t]*(?:```|~~~)")
_CODE_BLOCK = re.compile(r"^```", re.M)


def _words(md: str) -> list[str]:
    return re.findall(r"\w+", _MARKUP.sub(" ", md).lower())


def _loses_structure(strict: str, wide: str) -> bool:
    """True when the wide reading drops a link, table row or quoted line of the strict one,
    or leaves a code fence that Markdown readers cannot pair."""
    if set(_TARGETS.findall(strict)) - set(_TARGETS.findall(wide)):
        return True

    def shape(md: str) -> tuple[int, int, int, int]:
        lines = md.split("\n")
        fences = sum(bool(_FENCE.match(line)) for line in lines)
        return (sum(line.lstrip().startswith("|") for line in lines),
                sum(line.lstrip().startswith(">") for line in lines),
                fences % 2, sum("```" in line and not _FENCE.match(line) for line in lines))

    rows, quotes, unpaired, glued = shape(strict)
    wide_rows, wide_quotes, wide_unpaired, wide_glued = shape(wide)
    return wide_rows < rows or wide_quotes < quotes or wide_unpaired > unpaired or wide_glued > glued


def fuller_reading(strict: str, wide: str) -> str:
    """The wide reading when it holds paragraphs or code that the strict one lost and also keeps
    what the strict one has, in the same shape; otherwise the strict reading.

    On a page with code, what the strict reading leaves out is mostly headings, notes and short
    steps. There any addition counts if no word is lost, but only between the first and the last
    line of the strict reading: what stands around them is often a banner or a menu."""
    if _is_fuller(strict, wide):
        return wide
    if _CODE_BLOCK.search(strict):
        inside = _between_same_ends(strict, wide)
        if inside and _is_fuller(strict, inside, any_length=True):
            return inside
    return strict


def _between_same_ends(strict: str, wide: str) -> str:
    """The wide reading from the strict one's first line to its last. "" if they are not there."""
    ends = [line for line in strict.split("\n") if line.strip()]
    lines = wide.split("\n")
    if ends[0] not in lines or ends[-1] not in lines:
        return ""
    first = lines.index(ends[0])
    if not ends[0].startswith("#"):  # the heading that this text belongs to
        first = next((n for n in range(first - 1, -1, -1) if lines[n].startswith("#")), first)
    last = len(lines) - lines[::-1].index(ends[-1])
    return "\n".join(lines[first:last])


def _is_fuller(strict: str, wide: str, any_length: bool = False) -> bool:
    paragraphs = [line for line in strict.split("\n") if len(line) >= _PARAGRAPH_LINE]
    lines = {" ".join(_words(line)) for line in strict.split("\n")}
    everything = " " + " ".join(_words(strict)) + " "
    added, in_code = 0, False
    for line in wide.split("\n"):
        if _FENCE.match(line):
            in_code = not in_code
        else:
            words = " ".join(_words(line))
            if words not in lines and f" {words} " not in everything:
                plain = len(_LINKS.sub(" ", line).strip())
                if any_length or plain >= _PARAGRAPH_LINE or in_code:  # lines of code are short
                    added += plain
    if added <= (0 if any_length else ADDED_PARAGRAPHS) or _loses_structure(strict, wide):
        return False
    before = Counter(_words(strict))
    missing = sum((before - Counter(_words(wide))).values())
    if missing > (0 if any_length else MISSING_WORDS * sum(before.values())):
        return False
    # A paragraph that is no longer a line of its own was joined to another one.
    wide_lines = {" ".join(_words(line)) for line in wide.split("\n")}
    joined = sum(" ".join(_words(line)) not in wide_lines for line in paragraphs)
    return joined <= JOINED_PARAGRAPHS * len(paragraphs)


_OG_TYPE = re.compile(
    r"""<meta[^>]+(?:property|name)\s*=\s*["']?og:type["']?[^>]*content\s*=\s*["']?([\w.:-]+)"""
    r"""|<meta[^>]+content\s*=\s*["']?([\w.:-]+)["']?[^>]*(?:property|name)\s*=\s*["']?og:type""",
    re.I)


def looks_like_article(html: str) -> bool:
    m = _OG_TYPE.search(html[:200_000])
    kind = (m.group(1) or m.group(2) or "").lower() if m else ""
    return kind == "article" or bool(re.search(r'"@type"\s*:\s*"(News)?Article|"BlogPosting"', html[:400_000]))


_LINKS = re.compile(r"\[([^\]]*)\]\([^)]*\)|[ \t]+")


def long_document_share(html: str, article_md: str) -> bool:
    """True when the page is one long document (an RFC, a spec, a one-page manual) and the
    article extractor kept only a small part of it. Judged by one main container holding
    nearly all of the page's text, so long comment threads under news stories do not count."""
    if len(html) < 60_000:
        return False
    import lxml.html

    try:
        doc = lxml.html.fromstring(html)
    except Exception:
        return False
    for bad in doc.xpath("//script|//style|//noscript"):
        bad.drop_tree()
    total = len(" ".join(doc.text_content().split()))
    if total < 30_000 or len(article_md) > 0.15 * total:
        return False
    for el in doc.xpath("//main|//article|//*[@role='main']|//*[@id='content']"
                          "|//*[contains(concat(' ', normalize-space(@class), ' '), ' content ')]"):
        if len(" ".join(el.text_content().split())) > 0.8 * total:
            return True
    return False


def read_page(html: str, url: str, hidden: bool = False):
    """The content of the page as regions.py finds it; None when too little is left."""
    import lxml.html

    try:
        reading = regions.read(lxml.html.fromstring(_XML_DECL.sub("", html)), url, hidden)
    except (Exception, RecursionError):
        return None
    return reading if len(reading.markdown) >= regions.LEAST else None


def _prose(md: str) -> int:
    """Words outside links."""
    return len(re.findall(r"\w+", _LINKS.sub(" ", md)))


_XML_DECL = re.compile(r"^\s*<\?xml[^>]*\?>", re.I)


def choose_content(article_md: str, pruned_md: str, raw_md: str, is_article: bool,
                   long_doc: bool = False) -> str:
    """Pick the best Markdown for the page.

    Articles: the article extractor wins (it is far more precise).
    Other pages (docs indexes, app listings, product pages): the extractor tends
    to drop link lists and side facts, so the pruned page wins when it holds
    clearly more text.
    """
    article_md, pruned_md, raw_md = article_md.strip(), pruned_md.strip(), raw_md.strip()
    if long_doc:
        return pruned_md if len(pruned_md) > 0.5 * len(raw_md) else raw_md
    if not is_article and len(pruned_md) > 1.6 * len(article_md) and len(pruned_md) >= 250:
        return pruned_md
    return pick_markdown(raw_md, article_md, raw=False)


def pick_markdown(raw_md: str, fit_md: str, raw: bool) -> str:
    """Use the main content unless the extractor threw most of the page away
    (list pages, app stores and docs indexes often have little 'article')."""
    raw_md, fit_md = raw_md.strip(), fit_md.strip()
    # A whole-page Markdown dump is often 10-100x the article (menus, link lists),
    # so judge the extract by its own length, not by the ratio.
    if raw or len(fit_md) < 250:
        return raw_md
    return fit_md


# The empty element a JavaScript app fills: <div id="root"></div>, <app-root></app-root>.
_EMPTY_ELEMENT = re.compile(r"<(div|main|section|app-root)\b([^<>]*)>\s*</\1>", re.I)
_MOUNT_ID = re.compile(
    r"""(?:^|\s)id\s*=\s*["']?(?:root|app|application|main|content|__next|__nuxt|___gatsby|"""
    r"""react-root|svelte|q-app)(?:["'\s/]|$)""", re.I)
_SCRIPT = re.compile(r"<script\b([^<>]*)>", re.I)
_DATA_SCRIPT = re.compile(r"""type\s*=\s*["']?(application/(ld\+)?json|speculationrules)""", re.I)
_PARAGRAPH = re.compile(r"<p\b[^<>]*>([^<]{80,})", re.I)


def short_page_kind(html: str, text: str) -> str:
    """What a page with little text is: "complete" (nothing suggests that more is coming),
    "shell" (an app that draws its content with JavaScript) or "unsure"."""
    if not any(not _DATA_SCRIPT.search(m.group(1)) for m in _SCRIPT.finditer(html)):
        return "complete"
    mount = any(m.group(1).lower() == "app-root" or _MOUNT_ID.search(m.group(2)[:500])
                for m in _EMPTY_ELEMENT.finditer(html))
    if mount or JS_SHELL_HINTS.search(html) or JS_SHELL_HINTS.search(text):
        return "shell"
    return "complete" if _PARAGRAPH.search(html) else "unsure"


def drop_link_targets(md: str) -> str:
    """Markdown with links reduced to their text ("[a](https://x)" -> "a") and images to
    their alt text. Code, escaped brackets and other uses of brackets stay as they are."""
    out: list[str] = []
    fence = ""
    for line in md.split("\n"):
        mark = re.match(r"\s*(`{3,}|~{3,})", line)
        if fence:
            if mark and mark.group(1).startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
            out.append(line)
        elif mark and not (mark.group(1)[0] == "`" and "`" in line[mark.end():]):
            fence = mark.group(1)
            out.append(line)
        else:
            out.append(_drop_targets_in_line(line) if "](" in line else line)
    return "\n".join(out)


def _target_end(line: str, i: int) -> int:
    """Index just after the ")" closing the "(" at i, or -1. Link targets are short."""
    depth = 0
    for j in range(i, min(len(line), i + 4000)):
        c = line[j]
        if c == "(":
            depth += 1
            if depth > 32:
                return -1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j + 1
    return -1


def _drop_targets_in_line(line: str) -> str:
    out: list[str] = []
    opened: list[int] = []  # positions in out of "[" and "![" not closed yet
    last_tick: dict[int, int] = {}  # run length -> where the last such run of backticks starts
    for m in re.finditer(r"`+", line):
        last_tick[len(m.group())] = m.start()
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c == "\\" and i + 1 < n:
            out.append(line[i:i + 2])
            i += 2
        elif c == "`":
            j = i
            while j < n and line[j] == "`":
                j += 1
            end = j
            if last_tick.get(j - i, -1) >= j:  # a code span: copy it whole
                for m in re.compile(r"`+").finditer(line, j):
                    if len(m.group()) == j - i:
                        end = m.end()
                        break
            out.append(line[i:end])
            i = end
        elif c == "[" or (c == "!" and line[i + 1:i + 2] == "["):
            opened.append(len(out))
            out.append("[" if c == "[" else "![")
            i += len(out[-1])
        elif c == "]" and opened:
            start = opened.pop()
            end = _target_end(line, i + 1) if line[i + 1:i + 2] == "(" else -1
            if end > 0:
                out[start] = ""
                i = end
                if line[i:i + 1] == "[":
                    out.append(" ")  # two links side by side
            else:
                out.append(c)
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _cut_point(text: str, max_chars: int) -> int:
    """Where to cut: before a line, else before a word. The white space opens the next piece."""
    cut = next((at for at in (text.rfind("\n", 0, max_chars), text.rfind(" ", 0, max_chars)) if at > max_chars * 0.8), max_chars)
    kept = len(text[:cut].rstrip())
    return kept or cut


def truncate(text: str, max_chars: int | None) -> tuple[str, bool]:
    if max_chars is not None and max_chars < 1:
        raise ValueError("max_chars must be 1 or more")
    if max_chars is None or len(text) <= max_chars:
        return text, False
    cut = _cut_point(text, max_chars)
    return text[:cut].rstrip() + f"\n\n[... cut at {max_chars} characters]", True


def _markdown_title(text: str) -> str:
    m = re.search(r"^title:\s*(.+)$", text[:2000], re.M) if text.startswith("---") else None
    m = m or re.search(r"^#\s+(.+)$", text[:5000], re.M)
    return m.group(1).strip().strip("'\"")[:300] if m else ""


def _cut(page: Page, start: int, max_chars: int | None) -> Page:
    """A copy of page holding only the piece of Markdown that was asked for."""
    from dataclasses import replace

    if page.sections is not None and not page.ok:
        return page  # no such section, so nothing to cut
    full = page.markdown
    total = page.total_chars or len(full)
    piece = full[start:] if start else full
    if start and start >= len(full) and page.ok:
        return replace(page, ok=False, markdown="", chars=0, start=start, total_chars=total,
                       truncated=False,
                       error=f"start={start} is past the end of the "
                             f"{'outline' if page.sections is not None else 'section' if page.section else 'page'}"
                             f" ({len(full)} characters)")
    if max_chars is not None and max_chars < 1:
        raise ValueError("max_chars must be 1 or more")
    cut = max_chars is not None and len(piece) > max_chars
    nxt = None
    text = piece
    if cut:
        end = _cut_point(piece, max_chars)
        nxt = start + end
        text = piece[:end].rstrip() + (f"\n\n[... cut at {max_chars} characters; {total - nxt} more. "
                                       f"Continue with start={nxt}, or --start {nxt} on the command line]")
    hidden = page.hidden
    if hidden and hidden.get("id"):
        # Link removal can change the offset. Derive it from this view, not the cache.
        offset = full.find(copy_label(hidden))
        if offset >= 0:
            hidden = dict(hidden, marked_start=offset)
    return replace(page, hidden=hidden, markdown=text, chars=len(text), start=start, total_chars=total,
                   truncated=cut, next_start=nxt)


def _by_section(page: Page, section: str | None, outline: bool) -> Page:
    """A copy of page holding its outline, or only the text under one heading."""
    from dataclasses import replace

    from . import sections as sec

    if not page.ok:
        return page
    text, copies = _without_copies(page)
    found = _sections_of(page, text)
    one = None
    if section:
        try:
            one = sec.pick_section(found, section, text)
        except sec.NoSuchSection as e:
            return replace(page, ok=False, markdown="", chars=0, total_chars=0, error=str(e),
                           sections=[_section_dict(s) for s in found])
    name = sec.path_of(found, one) if one else ""
    if outline:
        shown = sec.inside(found, one) if one else found
        listed = sec.outline_text(shown) if one or any(s.number for s in shown) else ""
        return replace(page, markdown=listed, chars=len(listed), total_chars=len(listed), section=name,
                       sections=[_section_dict(s) for s in shown])
    body = text[one.start:one.end].strip()
    if copies:
        body += "\n\n" + copies
    return replace(page, markdown=body, chars=len(body), total_chars=len(body), section=name)


def _without_copies(page: Page) -> tuple[str, str]:
    """The page's own text, and the copies PageLamp put behind it: they are not part of the
    page's last section."""
    if page.hidden and page.hidden.get("id"):
        at = page.markdown.find(copy_label(page.hidden))
        if at >= 0:
            return page.markdown[:at].rstrip(), page.markdown[at:]
    return page.markdown, ""


def _sections_of(page: Page, text: str) -> list:
    from .sections import find_sections

    # A "# line" in a plain text file, a PDF or data is a comment or a number sign, not a heading.
    if page.mode in ("pdf", "text", "json", "csv", "tsv"):
        return []
    return find_sections(text, underlined=page.mode == "markdown")


def _section_dict(s) -> dict:
    return {"number": s.number, "title": s.title, "depth": s.depth, "start": s.start, "chars": s.chars}


def _check_section(section: str | None) -> str | None:
    if section is None:
        return None
    if not isinstance(section, str) or not section.strip() or len(section) > 500:
        raise ValueError("section must be a heading or its number from the outline, at most 500 characters")
    return section.strip()


class Reader:
    """Reads pages. Keep one Reader per process and reuse it."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self._http: AsyncWebCrawler | None = None
        self._client = None  # httpx.AsyncClient, created on first use
        self._browser: AsyncWebCrawler | None = None
        self._browser_lock = asyncio.Lock()
        self._browser_slots = asyncio.Semaphore(self.settings.max_browser_pages)
        self._read_slots = asyncio.Semaphore(self.settings.max_concurrent)
        self._busy = 0
        self._last_browser_use = 0.0
        self._reaper: asyncio.Task | None = None
        # origin -> (fetched at, parser or None when robots.txt could not be read)
        self._docs_hosts: set[str] = set()  # asked for HTML, see converted_with_menus()
        self._robots: OrderedDict[str, tuple[float, urllib.robotparser.RobotFileParser | None]] = OrderedDict()
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._host_last: dict[str, float] = {}
        self._cache: OrderedDict = OrderedDict()  # (url, mode, Want) -> (time, Page)
        ua = self.settings.user_agent
        self._robots_token = PRODUCT_TOKEN if PRODUCT_TOKEN.lower() in ua.lower() \
            else (ua.split("/")[0].split() or ["*"])[0]

    # ---- lifecycle ----

    async def __aenter__(self) -> "Reader":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        if self._reaper:
            self._reaper.cancel()
            try:
                await self._reaper
            except (asyncio.CancelledError, Exception):
                pass
            self._reaper = None
        for crawler in (self._http, self._browser):
            if crawler is not None:
                await crawler.close()
        if self._client is not None:
            await self._client.aclose()
        self._http = self._browser = self._client = None

    @property
    def browser_open(self) -> bool:
        return self._browser is not None

    async def _get_http(self) -> AsyncWebCrawler:
        if self._http is None:
            strategy = AsyncHTTPCrawlerStrategy(
                browser_config=HTTPCrawlerConfig(
                    headers={"User-Agent": self.settings.user_agent}, follow_redirects=True
                ),
                max_connections=8,
            )
            self._http = AsyncWebCrawler(crawler_strategy=strategy, config=BrowserConfig(verbose=False))
            await self._http.start()
        return self._http

    async def _get_browser(self) -> AsyncWebCrawler:
        async with self._browser_lock:
            if self._browser is None:
                cfg = BrowserConfig(
                    headless=True,
                    text_mode=True,
                    light_mode=True,
                    user_agent=self.settings.user_agent,
                    verbose=False,
                    extra_args=["--renderer-process-limit=2"],
                )
                self._browser = AsyncWebCrawler(config=cfg)
                if not self.settings.allow_private_hosts:
                    fake_ok = self.settings.allow_fake_ip

                    async def guard(page, context=None, **kw):
                        return await _guard_context(page, context, fake_ip_ok=fake_ok, **kw)

                    self._browser.crawler_strategy.set_hook("on_page_context_created", guard)
                self._browser.crawler_strategy.set_hook("before_return_html", _capture_clean_page)
                await self._browser.start()
                if self._reaper is None or self._reaper.done():
                    self._reaper = asyncio.create_task(self._close_when_idle())
            self._last_browser_use = time.monotonic()
            return self._browser

    async def _close_when_idle(self) -> None:
        while True:
            await asyncio.sleep(min(30, self.settings.browser_idle_seconds))
            async with self._browser_lock:
                idle = time.monotonic() - self._last_browser_use
                if self._browser and self._busy == 0 and idle >= self.settings.browser_idle_seconds:
                    await self._browser.close()
                    self._browser = None
                    return

    # ---- politeness ----

    async def allowed_by_robots(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        cached = self._robots.get(origin)
        if cached is None or time.monotonic() - cached[0] > ROBOTS_TTL:
            parser: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
            try:
                r, body = await self._download(origin + "/robots.txt", 10,
                                               max_bytes=MAX_ROBOTS_BYTES, retry=False)
                if r.status_code in (401, 403):
                    parser.disallow_all = True
                elif r.status_code >= 400:
                    parser.allow_all = True
                else:
                    parser.parse(body.decode("utf-8", "replace").splitlines())
            except Exception:
                parser = None  # robots.txt unreachable: treat as allowed
            self._robots[origin] = (time.monotonic(), parser)
            self._robots.move_to_end(origin)
            while len(self._robots) > MAX_CACHED_SITES:
                self._robots.popitem(last=False)
        parser = self._robots[origin][1]
        return True if parser is None else parser.can_fetch(self._robots_token, url)

    async def _wait_turn(self, url: str) -> None:
        host = urlsplit(url).netloc.lower()
        if len(self._host_last) > MAX_CACHED_SITES:
            old = time.monotonic() - max(60.0, self.settings.per_host_delay)
            for h in [h for h, t in self._host_last.items() if t < old]:
                lock = self._host_locks.get(h)
                if lock is None or not lock.locked():
                    self._host_last.pop(h, None)
                    self._host_locks.pop(h, None)
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            wait = self._host_last.get(host, 0) + self.settings.per_host_delay - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._host_last[host] = time.monotonic()

    # ---- reading ----

    @staticmethod
    def _to_page(res, mode: str, raw: bool, url: str | None = None,
                 html: str | None = None, selector: str | None = None,
                 found: list[dict] | None = None, keep_hidden: bool = False,
                 notes: list[str] | None = None, drop_hidden: bool = False,
                 docs: bool = False) -> Page:  # noqa: D401
        md = res.markdown
        page_url = url or res.url
        html = html if html is not None else (res.html or "")
        raw_md = getattr(md, "raw_markdown", None) or str(md or "")
        if selector and not _selector_matches(html, selector):
            return Page(url=page_url, ok=False, mode=mode, status=res.status_code,
                        error=f"nothing on the page matches the selector {selector!r}")
        reading = None if raw or selector else read_page(
            html, page_url, hidden=keep_hidden or any(note.startswith("Kept") for note in notes or []))
        document = bool(reading and reading.marked and (docs or reading.manual))
        if reading and (document or reading.listing or not looks_like_article(html)):
            text = reading.markdown
        elif raw or selector:
            text = tidy_markdown(raw_md)
        else:
            article = extract_main(html, page_url)
            text = choose_content(article, getattr(md, "fit_markdown", None) or "", raw_md,
                                  looks_like_article(html), long_document_share(html, article))
            if text == article.strip():
                text = fuller_reading(text, extract_main(html, page_url, wide=True).strip())
                try:
                    text = restore_headings(text, html)
                except Exception:
                    pass  # the text without its headings is still right
            text = tidy_markdown(text)
            if reading and _prose(reading.markdown) > 2 * _prose(text):  # the article reader lost most of it
                text = reading.markdown
        title = ((res.metadata or {}).get("title") or "").strip()
        meta = page_metadata(html, page_url)
        hidden = None
        if notes and SKIPPED in notes:
            hidden = {"notes": notes}
        elif not keep_hidden:
            original = text, title, meta, found
            try:
                meta = meta.copy()
                description = meta.get("description", "")
                if description and looks_like_instruction(description):
                    found = [*(found or []), {"how": "meta description", "text": description[:200],
                                              "chars": len(description), "instruction": True,
                                              "passage": description}]
                    if drop_hidden:
                        meta["description"] = ""
                text, left = strip_invisible(text)
                title, title_count = strip_invisible(title)
                removed = left + title_count
                for key, value in meta.items():
                    if isinstance(value, str):
                        meta[key], n = strip_invisible(value)
                        if key == "description" and not n:
                            n = description_invisibles(html, meta[key])
                        removed += n
                hidden = summary(found or [], removed)
                hidden["action"] = "removed" if drop_hidden else "copied"
                text = render_passages(text, found, drop_hidden, hidden)
                if notes:
                    hidden["notes"] = notes
            except Exception:
                text, title, meta, found = original
                # Only explicit removal separated the originals from the DOM.
                if drop_hidden:
                    text = "\n\n".join([text, *(item["passage"] for item in found or [])]).strip()
                hidden = {"notes": [SKIPPED]}
        links = same_site_links(html, page_url)
        page = Page(
            links=links, **meta, hidden=hidden,
            url=page_url, ok=bool(res.success and text), markdown=text, title=title, mode=mode,
            status=res.status_code, chars=len(text),
            error=None if res.success and text else
            "the page has no readable text" if res.success else
            _short_error(Exception(res.error_message or "fetch failed")),
        )
        page.whole_document = bool(document)
        return page

    def _make_client(self) -> httpx.AsyncClient:
        ctx = ssl.create_default_context(cafile=certifi.where())
        transport = httpx.AsyncHTTPTransport(verify=ctx, retries=0)
        guarded = not self.settings.allow_private_hosts
        if guarded:
            pool = getattr(transport, "_pool", None)
            if pool is None or not hasattr(pool, "_network_backend"):
                raise RuntimeError("this httpx version cannot be limited to public addresses")
            pool._network_backend = _PublicOnlyBackend(self.settings.allow_fake_ip)
        return httpx.AsyncClient(
            transport=transport, follow_redirects=True, max_redirects=8,
            trust_env=not guarded,  # an environment proxy would hide the real destination
            headers={"User-Agent": self.settings.user_agent,
                     # Sites that can serve Markdown (many docs sites do) send it instead of HTML.
                     "Accept": "text/markdown," + HTML_ACCEPT,
                     "Accept-Language": "en-US,en;q=0.8"},
        )

    async def _download(self, url: str, timeout: int, max_bytes: int = MAX_BYTES,
                        retry: bool = True, html_only: bool = False):
        """GET with httpx: one retry on timeouts, dropped connections and 502-504; size cap."""
        if self._client is None:
            self._client = self._make_client()
        last_error: Exception | None = None
        for attempt in range(2 if retry else 1):
            try:
                headers = {"Accept": HTML_ACCEPT} if html_only else None
                async with self._client.stream("GET", url, timeout=timeout, headers=headers) as r:
                    length = r.headers.get("content-length", "")
                    if length.isdigit() and int(length) > max_bytes:
                        raise ValueError(f"the page is larger than {max_bytes // 1_000_000 or 1} MB")
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise ValueError(f"the page is larger than {max_bytes // 1_000_000 or 1} MB")
                    if r.status_code in (502, 503, 504) and attempt == 0 and retry:
                        await asyncio.sleep(3)
                        continue
                    return r, bytes(body)
            except httpx.ConnectError as e:
                if _BLOCKED in str(e):
                    raise _Blocked() from e
                last_error = e
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
                last_error = e
            if attempt == 0 and retry:
                await asyncio.sleep(3)
        raise last_error or RuntimeError("fetch failed")

    async def _fetch_http(self, url: str, want: Want, timeout: int) -> Page:
        host = urlsplit(url).netloc.lower()
        docs = not want.raw and not want.selector
        if docs and host in self._docs_hosts:  # its HTML is what we want, see converted_with_menus()
            page = await self._fetch_http_once(url, want, timeout, docs=True)
            if page.whole_document or page.mode == "blocked" or page.status == 429:
                return page
            await self._wait_turn(url)
            again = await self._fetch_http_once(url, want, timeout)
            return again if again.ok else page
        page = await self._fetch_http_once(url, want, timeout, html_only=bool(want.selector))
        if docs and page.ok and page.with_menus:
            await self._wait_turn(url)
            again = await self._fetch_http_once(url, want, timeout, docs=True)
            if not again.ok or not again.whole_document:
                return page  # the Markdown has menus in it, but it is complete
            if len(self._docs_hosts) < MAX_CACHED_SITES:
                self._docs_hosts.add(host)
            return again
        # Some sites answer the Markdown request badly (a 404, or their raw MDX source as
        # plain text) while serving the page as HTML. Ask again for HTML only.
        path = urlsplit(url).path
        no_ext = "." not in path.rsplit("/", 1)[-1]
        if no_ext and page.mode != "blocked" and (
                (not page.ok and page.status in (404, 406, 415, 500))
                or (page.ok and page.mode == "text")):
            again = await self._fetch_http_once(url, want, timeout, html_only=True)
            if again.ok or not page.ok:
                return again
        return page

    async def _fetch_http_once(self, url: str, want: Want, timeout: int, html_only: bool = False,
                               docs: bool = False) -> Page:
        raw = want.raw
        try:
            r, body = await self._download(url, timeout, html_only=html_only or docs)
        except _Blocked:
            return Page(url=url, ok=False, mode="blocked", error=PRIVATE_ERROR)
        except Exception as e:
            msg = str(e) or type(e).__name__
            if "Timeout" in type(e).__name__:
                msg = "the site did not answer in time"
            elif isinstance(e, httpx.ConnectError):
                msg = f"could not connect to {urlsplit(url).hostname}" + (f" ({e})" if str(e) else "")
            return Page(url=url, ok=False, mode="http", error=msg[:300])
        final = str(r.url)
        ctype = r.headers.get("content-type", "").lower()
        if r.status_code >= 400:
            text = body[:20000].decode("utf-8", "replace")
            return Page(url=final, ok=False, mode="http", status=r.status_code,
                        markdown=text if "html" in ctype else "", error=f"HTTP {r.status_code}")
        kind = kind_of(body, ctype, final)
        if kind != "html":
            if want.selector:
                return Page(url=final, ok=False, mode=kind, status=r.status_code,
                            error="selector works only on web pages")
            page = await asyncio.to_thread(file_page, final, body, kind, _declared_charset(ctype))
            page.status = r.status_code
            if kind == "markdown":
                page.links = await asyncio.to_thread(markdown_links, page.markdown, final)
                page.with_menus = converted_with_menus(r.headers, page.markdown)
            return page
        html = decode(body, _declared_charset(ctype))
        keep_all = want.raw or bool(want.selector)
        html, fixed, found, notes = await asyncio.to_thread(
            _prepare_html, html, keep_all, want.keep_hidden, selector=want.selector, drop_hidden=want.drop_hidden)
        try:
            res = await (await self._get_http()).arun("raw:" + fixed, config=_run_config(timeout, browser=False, base_url=final,
                                                                  want=want))
        except Exception as e:
            return Page(url=final, ok=False, mode="http", error=_short_error(e))
        page = await asyncio.to_thread(self._to_page, res, "http", raw, final, html, want.selector,
                                       found, want.keep_hidden, notes, want.drop_hidden, docs)

        page.status = r.status_code
        if not page.ok and page.status == 200 and "minimal_text" not in (page.error or ""):
            page.ok, page.error = bool(page.markdown), page.error if not page.markdown else None
        if page.status == 200 and len(page.markdown) < 3000 and not keep_all:
            page.short_kind = short_page_kind(html, page.markdown)
            if page.short_kind == "complete" and page.markdown:
                page.ok, page.error = True, None  # Crawl4AI calls any tiny page "blocked"
        return page

    async def _fetch_browser(self, url: str, want: Want, timeout: int) -> Page:
        raw = want.raw
        async with self._browser_slots:
            self._busy += 1
            try:
                crawler = await self._get_browser()
                cleaned = []
                token = _drop_snapshot.set(cleaned if want.drop_hidden else None)
                try:
                    res = await crawler.arun(url, config=_run_config(timeout, browser=True, want=want))
                finally:
                    _drop_snapshot.reset(token)
                html, found, notes = res.html or "", [], []
                fixed = None
                js = getattr(res, "js_execution_result", None) or {}
                before = next((r for r in js.get("results") or [] if isinstance(r, str)), None)
                if res.success and html and not want.keep_hidden:
                    # Measurements are separate from the HTML Crawl4AI used for
                    # the article, selector, Markdown and links.
                    results = cleaned if want.drop_hidden else js.get("results") or []
                    snapshot = results[0] if results else None
                    if not isinstance(snapshot, str):
                        notes.append(SKIPPED)
                    elif want.drop_hidden:
                        filtered, found = await asyncio.to_thread(
                            drop_hidden_html, snapshot, browser=True, selector=want.selector,
                            notes=notes, remove=True, protect_content=True)
                        if found:
                            html = filtered
                            fixed = await asyncio.to_thread(_fix_code_lines, html)
                    else:
                        _, found = await asyncio.to_thread(
                            drop_hidden_html, snapshot, browser=True, selector=want.selector,
                            notes=notes, remove=False)
                if res.success and html and (fixed is not None or "<pre" in html):
                    # As for an unchecked read, only code lines need a second
                    # conversion unless removal explicitly changed the input.
                    if fixed is None:
                        fixed = await asyncio.to_thread(_fix_code_lines, html)
                    again = await (await self._get_http()).arun(
                        "raw:" + fixed,
                        config=_run_config(timeout, browser=False, base_url=res.url, want=want))
                    if again.success:
                        res.markdown = again.markdown
                    elif want.drop_hidden:
                        return Page(url=url, mode="browser", ok=False,
                                    error="could not convert filtered HTML to Markdown")
                page = await asyncio.to_thread(self._to_page, res, "browser", raw, None, html,
                                               want.selector, found, want.keep_hidden, notes, want.drop_hidden)
                if before and not raw and not want.selector and _body_chars(page) < SHORT_AFTER_CLEANUP:
                    page = await self._restore_main(res, before, page, want, timeout)
                return page
            except Exception as e:
                if "Executable doesn't exist" in str(e) or "playwright install" in str(e):
                    msg = NO_BROWSER
                else:
                    msg = _short_error(e)
                return Page(url=url, ok=False, mode="browser", error=msg)
            finally:
                self._busy -= 1
                self._last_browser_use = time.monotonic()

    async def _restore_main(self, res, before: str, page: Page, want: Want, timeout: int) -> Page:
        """Crawl4AI's overlay cleanup can take the article with it. When little text is left
        and the page's main region was lost, read that region as it was before."""
        if (res.status_code or 200) >= 400:
            return page
        try:
            html = await asyncio.to_thread(lost_main, before, res.html or "")
            if html is None:
                return page
            notes, found = [], []
            if not want.keep_hidden:
                _, found = await asyncio.to_thread(drop_hidden_html, before, browser=True, notes=notes,
                                                   remove=want.drop_hidden, protect_content=want.drop_hidden)
            if want.drop_hidden:
                html, _ = await asyncio.to_thread(drop_hidden_html, html, browser=True, protect_content=True)
            fixed = await asyncio.to_thread(_fix_code_lines, html)
            again = await (await self._get_http()).arun(
                "raw:" + fixed, config=_run_config(timeout, browser=False, base_url=res.url, want=want))
            if not again.success:
                return page
            again.status_code = res.status_code
            full = await asyncio.to_thread(self._to_page, again, "browser", False, res.url, html, None,
                                           found, want.keep_hidden, notes, want.drop_hidden)
            if not full.ok or _body_chars(full) <= _body_chars(page):
                return page
            short = page.markdown[:_body_chars(page)]
            extra = await asyncio.to_thread(missing_blocks, short, full.markdown, before,
                                            [f["passage"] for f in found] if want.drop_hidden else [])
            full.links = await asyncio.to_thread(same_site_links, before, full.url)
            for name in page_metadata("", full.url):  # a byline can sit outside the main region
                setattr(full, name, getattr(full, name) or getattr(page, name))
        except Exception:
            return page  # the first result stands
        if extra:
            end = _body_chars(full)
            parts = (full.markdown[:end], extra, full.markdown[end:])
            full.markdown = "\n\n".join(part.strip() for part in parts if part.strip())
            full.chars = len(full.markdown)
        return full

    async def read(self, url: str, mode: str = "auto", raw: bool = False,
                   max_chars: int | None = None, timeout: int = 30, *, start: int = 0,
                   selector: str | None = None, wait_for: str | None = None,
                   fresh: bool = False, links: bool = True, keep_hidden: bool = False, drop_hidden: bool = False,
                   section: str | None = None, outline: bool = False) -> Page:
        """Read one page. fresh=True skips the cache (the result still refreshes it).

        HTML and file matches stay in place with copies at the end. Set
        drop_hidden to omit small, unstructured HTML matches or keep_hidden
        to bypass checks and character cleanup.

        start and max_chars cut the Markdown: read a long page in pieces by passing
        page.next_start as start. Pieces come from a short-lived cache, so the page
        is fetched once. selector keeps only the part of the page matching a CSS
        selector; wait_for makes the browser wait for a CSS selector first.
        links=False keeps the text of links and leaves out their addresses.

        outline=True returns the page's headings instead of its text, each with a number and
        a length. section="Installation" (or that number) returns only the text under one
        heading, unchanged; with both, the outline of that section. start and max_chars then
        count within what is returned.
        """
        section = _check_section(section)
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        if max_chars is not None and (isinstance(max_chars, bool) or max_chars < 1):
            raise ValueError("max_chars must be 1 or more")
        if isinstance(timeout, bool) or not 1 <= timeout <= 300:
            raise ValueError("timeout must be between 1 and 300 seconds")
        if isinstance(start, bool) or start < 0:
            raise ValueError("start must be 0 or more")
        for name, value in (("selector", selector), ("wait_for", wait_for)):
            if value is not None and (not value.strip() or len(value) > 500):
                raise ValueError(f"{name} must be a CSS selector of at most 500 characters")
        want = Want(raw=raw, selector=(selector or "").strip() or None,
                    wait_for=(wait_for or "").strip() or None, keep_hidden=bool(keep_hidden),
                    drop_hidden=bool(drop_hidden))
        key = (url.strip(), mode, want)
        page = None if fresh else self._cache_get(key)
        if page is None:
            # A long list is read a few pages at a time; the timeout counts from
            # when a page's turn comes, not from when it was queued.
            async with self._read_slots:
                page = await self._read(url, mode, want, timeout)
            if page.ok:
                self._cache_put(key, page)
        if not links and page.ok:
            from dataclasses import replace
            text = await asyncio.to_thread(drop_link_targets, page.markdown)
            page = replace(page, markdown=text, chars=len(text), total_chars=len(text))
        if section or outline:
            page = await asyncio.to_thread(_by_section, page, section, outline)
        piece = _cut(page, start, max_chars)
        if piece.next_start and not start and not section and not outline:
            found = await asyncio.to_thread(_sections_of, page, _without_copies(page)[0])
            piece.headings_ahead = len([s for s in found if s.number]) if len(found) > 2 else 0
        return piece

    def _cache_get(self, key) -> Page | None:
        hit = self._cache.get(key)
        if hit is None:
            return None
        if time.monotonic() - hit[0] > self.settings.cache_seconds:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return hit[1]

    def _cache_put(self, key, page: Page) -> None:
        if self.settings.cache_seconds <= 0:
            return
        self._cache[key] = (time.monotonic(), page)
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_PAGES:
            self._cache.popitem(last=False)


    async def _read(self, url: str, mode: str, want: Want, timeout: int) -> Page:
        try:
            url = _normalise(url)
        except ValueError as e:
            return Page(url=url, ok=False, mode="invalid", error=str(e))
        if not self.settings.allow_private_hosts and \
                await is_private_host(url, self.settings.allow_fake_ip):
            if not await _resolves(url):
                return Page(url=url, ok=False, mode="http",
                            error=f"could not find the site {urlsplit(url).hostname!r}; check the address")
            error = PRIVATE_ERROR + " (use --allow-private for your own machine)"
            if not self.settings.allow_fake_ip and await only_fake_ips(url):
                error = FAKE_IP_ERROR
            return Page(url=url, ok=False, mode="blocked", error=error)
        if self.settings.respect_robots and not await self.allowed_by_robots(url):
            return Page(url=url, ok=False, mode="robots",
                        error="robots.txt asks automated readers not to fetch this page")
        await self._wait_turn(url)

        raw_url = github_raw_url(url) if not want.selector and not want.raw else None
        if raw_url and self.settings.respect_robots and not await self.allowed_by_robots(raw_url):
            raw_url = None
        if raw_url and mode in ("auto", "http"):
            page = await self._fetch_http(raw_url, want, timeout)
            if page.ok:
                page.url = url
                await asyncio.to_thread(self._clean_document, page, want.keep_hidden, want.drop_hidden)
                return page
        if mode in ("auto", "http"):
            page = await self._fetch_http(url, want, timeout)
            if page.status is None:
                page.status = error_status(page.error)
            # Only a page that loaded but came back nearly empty (a JavaScript app)
            # is worth a browser. Errors, refusals and rate limits are not.
            # Crawl4AI labels a near-empty page "blocked (minimal_text)"; with a 200
            # status that is just a page whose content is drawn by JavaScript.
            empty_shell = (not page.ok and page.status == 200
                           and ("minimal_text" in (page.error or "")
                                or page.error == "the page has no readable text"))
            thin = empty_shell or (page.ok and (
                (page.chars < MIN_CHARS and page.short_kind != "complete")
                or (page.chars < 3000 and JS_SHELL_HINTS.search(page.markdown))))
            if mode == "auto" and thin and page.mode == "http" \
                    and not looks_like_challenge(page.markdown, page.status):
                plain, page = page, await self._fetch_browser(url, want, timeout)
                if page.error == NO_BROWSER and plain.ok and plain.short_kind == "unsure":
                    # Better a short text with a note than nothing at all.
                    page = plain
                    page.note = ("this short page was read without the headless browser; if something "
                                 "is missing, run `pagelamp setup` once and read it again")
        else:
            page = await self._fetch_browser(url, want, timeout)

        if page.status == 429:
            return Page(url=url, ok=False, mode=page.mode, status=429,
                        error="the site says too many requests; wait before trying again")
        if not page.ok and page.mode == "browser" and "ERR_BLOCKED_BY_CLIENT" in (page.error or ""):
            return Page(url=url, ok=False, mode="blocked", error=PRIVATE_ERROR)
        if len(page.markdown) < 3000 and DECLARE_HINTS.search(page.markdown):
            return Page(url=url, ok=False, mode=page.mode, status=page.status,
                        error="the site asks automated readers to say who they are; "
                              "add --user-agent \"Your Name you@example.com\"")
        if looks_like_challenge(page.markdown, page.status):
            return Page(url=url, ok=False, mode=page.mode, status=page.status,
                        error="the site asked for a human check (CAPTCHA or bot challenge); "
                              "PageLamp does not get around these")
        if not page.ok and page.status in (401, 403):
            page.error = f"the site refused the request (HTTP {page.status})"
        await asyncio.to_thread(self._clean_document, page, want.keep_hidden, want.drop_hidden)
        return page

    @staticmethod
    def _clean_document(page: Page, keep_hidden: bool, drop_hidden: bool = False) -> None:
        """Apply the same final text pass to local and fetched documents."""
        if page.ok and page.hidden is None and not keep_hidden:
            try:
                text, n = strip_invisible(page.markdown)
                title, title_count = strip_invisible(page.title or "")
                matching_title = title if title and looks_like_instruction(title) else ""
                text, found = document_passages(text, matching_title)
                if found or n or title_count or drop_hidden:
                    report = summary(found, n + title_count)
                    titles = sum(item["how"] == "file title" for item in found)
                    lines = len(found) - titles
                    report.update(lines=lines, titles=titles)
                    notes = []
                    if found:
                        report["action"] = "copied"
                        text = render_file(text, found, report)
                        if lines:
                            subject = "1 line matches" if lines == 1 else f"{lines} lines match"
                            notes.append(f"{subject} instruction patterns (not checked for visibility).")
                        if titles:
                            notes.append("The file title matches an instruction pattern (not checked for visibility).")
                    if drop_hidden:
                        notes.append("Removal applies only to HTML. File lines stay in place.")
                    if notes:
                        report["notes"] = notes
                    page.hidden = report
                page.markdown, page.title = text, title
                if not text.strip():
                    page.ok, page.error = False, "the document has no readable text"
            except Exception:
                page.hidden = {"lines": 0, "notes": ["File check skipped after an error."]}
        page.chars = page.total_chars = len(page.markdown)

    async def screenshot(self, url: str, timeout: int = 30) -> tuple[bytes | None, str | None]:
        """A PNG of the whole page, rendered in the headless browser: (png, error)."""
        import base64

        try:
            url = _normalise(url)
        except ValueError as e:
            return None, str(e)
        if not self.settings.allow_private_hosts and \
                await is_private_host(url, self.settings.allow_fake_ip):
            return None, PRIVATE_ERROR
        if self.settings.respect_robots and not await self.allowed_by_robots(url):
            return None, "robots.txt asks automated readers not to fetch this page"
        await self._wait_turn(url)
        if url.lower().split("?")[0].endswith(".pdf"):
            return None, "this address is a file, not a web page; screenshots work only on pages"
        from playwright.async_api import async_playwright

        async with self._browser_slots:
            try:
                async with async_playwright() as pw:
                    browser = await pw.chromium.launch(headless=True)
                    try:
                        context = await browser.new_context(
                            viewport={"width": 1280, "height": 900},
                            user_agent=self.settings.user_agent)
                        if not self.settings.allow_private_hosts:
                            await _guard_context(None, context, self.settings.allow_fake_ip)
                        page = await context.new_page()
                        resp = await page.goto(url, wait_until="load", timeout=timeout * 1000)
                        if resp is None:
                            return None, "this address is a file, not a web page; screenshots work only on pages"
                        ctype = (resp.headers.get("content-type") or "").lower()
                        if ctype and "html" not in ctype:
                            return None, "this address is a file, not a web page; screenshots work only on pages"
                        if resp.status >= 400:
                            return None, f"the site answered HTTP {resp.status}"
                        try:
                            await page.wait_for_load_state("networkidle", timeout=5000)
                        except Exception:
                            pass
                        text = await page.inner_text("body")
                        if looks_like_challenge(text, resp.status):
                            return None, "the site asked for a human check; PageLamp does not get around these"
                        return await page.screenshot(full_page=True, type="png"), None
                    finally:
                        await browser.close()
            except Exception as e:
                if "ERR_BLOCKED_BY_CLIENT" in str(e):
                    return None, PRIVATE_ERROR
                if "Download is starting" in str(e):
                    return None, "this address is a file, not a web page; screenshots work only on pages"
                return None, _short_error(e)

    async def read_bytes(self, data: bytes, name: str, raw: bool = False,
                         max_chars: int | None = None, start: int = 0,
                         keep_hidden: bool = False, drop_hidden: bool = False,
                         section: str | None = None, outline: bool = False) -> Page:
        """Read a document you already have (a local file, an upload): HTML, PDF, Office,
        EPUB, JSON, CSV, feeds or text. Nothing is fetched; links in HTML are not followed."""
        section = _check_section(section)
        want = Want(raw=raw, keep_hidden=keep_hidden, drop_hidden=drop_hidden)
        label = name if "://" in name else "file://" + name
        kind = kind_of(data, "", label)
        if kind == "html":
            html, fixed, found, notes = await asyncio.to_thread(
                _prepare_html, decode(data), raw, keep_hidden, drop_hidden=drop_hidden)
            res = await (await self._get_http()).arun(
                "raw:" + fixed, config=_run_config(30, browser=False, want=want))
            page = await asyncio.to_thread(self._to_page, res, "html", raw, label, html, None,
                                           found, keep_hidden, notes, drop_hidden)
            page.links = []
            page.ok = bool(page.markdown)
            page.error = None if page.ok else "the file has no readable text"
        else:
            page = await asyncio.to_thread(file_page, label, data, kind)
        await asyncio.to_thread(self._clean_document, page, keep_hidden, drop_hidden)
        if section or outline:
            page = await asyncio.to_thread(_by_section, page, section, outline)
        return _cut(page, start, max_chars)

    async def read_many(self, urls: list[str], **kw) -> list[Page]:  # noqa: D102
        """Read several pages; a URL listed twice is read once."""
        unique = list(dict.fromkeys(urls))
        pages = await asyncio.gather(*(self.read(u, **kw) for u in unique))
        by_url = dict(zip(unique, pages))
        return [by_url[u] for u in urls]


async def _guard_context(page, context=None, fake_ip_ok: bool = False, **_kw):
    """Browser hook: abort any request (page, redirect, frame, script, fetch) to a private address.

    Chromium does its own DNS lookup after this check, so a name whose answer changes
    in between is not caught here. Hosted setups should also run without network
    access to private ranges (a container does this).
    """
    if context is not None and not getattr(context, "_pagelamp_guarded", False):
        context._pagelamp_guarded = True

        async def handle(route):
            if await request_allowed(route.request.url, fake_ip_ok):
                await route.continue_()
            else:
                await route.abort("blockedbyclient")

        await context.route("**/*", handle)
    return page
