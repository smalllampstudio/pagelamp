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
import functools
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import time
import warnings
from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass, field, replace
from html import unescape as html_unescape
from urllib.parse import urlsplit

import certifi
import httpcore
import httpx

from . import __version__
from . import learned, regions
from .browser import Browser, BrowserError, NoBrowser, PrivateAddress, PublicProxy, missing
from .codeblocks import mark_code, unmark_code
from .doubles import no_empty_offers, once
from .formats import convert, decode, kind_of
from .gaps import (fill_sections, letters, no_stray_indents, only_frame_left, open_scripts, put_back, put_rest, put_stated, says_gone, stated,
                   told_by_scripts, typed_code, walled)
from .headings import restore_headings
from .hidden import (SKIPPED, VISIBILITY_JS, copy_label, description_invisibles,
                     document_passages, drop_hidden_html, looks_like_instruction,
                     render_file, render_passages, strip_invisible, summary)
from .images import add_from_whole, add_pictures, lift_images, mark_images, put_images
from .metadata import json_ld
from .overlays import drop_overlays, forget_looks
from .prices import add_line, has_price, mend, offer
from .robots import Robots
from .video import card_address, from_card, page_of_player, read_video, video_id
from .sites import Found, Got, NotFound, TryPage, part_to_read, read_site
from .tables import square_tables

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
DOUBTED = 5000  # letters; a longer text has something to read in any case
AGREE = .9  # share of words; when the rules and the model in learned.py differ more than this, the model decides
DOUBT = .12  # when the chance that a page has its content is below this, a browser is tried and the reader is told
MIN_CHARS = 400  # below this, auto mode tries the browser unless the page looks complete
NO_TEXT = "the page has no readable text"
NO_CONTENT = "this may be only what stands around the content of the page; the content itself seems to be missing"
ROBOTS_ERROR = ("robots.txt asks automated readers not to fetch this page; you can save it in your browser "
                "and read the file: pagelamp saved-page.html")
HUMAN_CHECK = "the site asked for a human check (CAPTCHA or bot challenge); PageLamp does not get around these"
COOKIES_FIRST = ("the site asks about cookies before it shows the page; the browser mode answers \"Reject all\" "
                 "(run `pagelamp setup` once if it is missing)")
_COOKIE_PAGE = re.compile(r"^(?:consent|guce)\.")  # consent.youtube.com, consent.google.com, guce.yahoo.com
MAX_ROBOTS_BYTES = 512_000
MAX_LINKS = 500
# trafilatura asks urllib3 for SOCKS on import; it fetches nothing here
warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

CHALLENGE_HINTS = re.compile(
    r"just a moment\.\.\.|checking your browser|verify you are human|"
    r"are you a robot|whether (or not )?you are a human|captcha|attention required|"
    r"enable javascript and cookies to continue|robot or human\?|verifying your browser|"
    r"unusual traffic from your (?:computer )?network|confirm you.re not a (?:ro)?bot|"
    r"a required part of this site couldn.t load|your request is being verified|"
    r"(?:verif\w+|confirm\w*|check\w*|mak\w+ sure|ensur\w+) (?:that )?you.{1,6}(?: are)? ?not a (?:ro)?bot",
    re.I,
)
_NOT_A_BOT = r"(?:verif\w+|confirm\w*|check\w*|mak\w+ sure|ensur\w+) (?:that )?you.{1,6}(?: are)? ?not a (?:ro)?bot"
_ASKS_FIRST = re.compile(rf"\W*(?:please )?{_NOT_A_BOT}", re.I)  # the page begins with it and then explains itself at length
_ANUBIS = re.compile(r"<script\b[^<>]*\bid=[\"']?anubis_challenge\b", re.I)  # a check that is used in many languages
_SENT_TO_CHECK = re.compile(r"<meta[^<>]*http-equiv=.?refresh[^<>]*/(?:sgcaptcha|cdn-cgi/challenge|\.well-known/[^<>]{0,40}(?:captcha|challenge))", re.I)  # an empty page that leads to a check
_AMAZON_ASKS = re.compile(r"<form[^>]*/errors(?:_page)?/validateCaptcha\b", re.I)  # its page has the language of the shop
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

    passages: list[dict] | None = None  # where the text comes from, when a question was asked: heading, start, chars
    answered: bool | None = None  # whether the passages seem to answer the question; None when that is not certain

    left_out: list[dict] | None = None  # the parts of the page that are not in the text, when asked for

    # Set while reading a page with little text, see short_page_kind(). Not part of the result.
    short_kind = "unsure"

    # No content was found, so the text is all there is: usually the menus around it. Not part of the result.
    only_frame = False

    # The model in learned.py thinks that the page came without its content. Not part of the result.
    doubt = False

    # The page sells something and names no price: its scripts fill it in. Not part of the result.
    no_price = False

    # The text is in the data for the page's scripts, see gaps.told_by_scripts(). Not part of the result.
    in_scripts = False

    # The words each link of the page is on, the file its search box reads and the address it leads to. Not part of the result.
    link_words = None
    search_file = ""
    search_page = ""

    # The site made this Markdown from the whole page, see converted_with_menus(). Not part of the result.
    with_menus = False
    by_cdn = False  # see converted_by_cdn()
    # The text is the document a docs site marks in its HTML. Not part of the result.
    whole_document = False

    # The text of a damaged PDF, without headings. Not part of the result.
    plain_text = False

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
        if self.passages is None:
            del d["passages"], d["answered"]
        if self.left_out is None:
            del d["left_out"]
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


_FOR_SUBSCRIBERS = re.compile(r"\"isAccessibleForFree\\?\"\s*:\s*\\?\"?(?:https?://schema\.org/)?false", re.I)
_EXPIRED = re.compile(r"expired|not_?-?found|unavailable|discontinued|sold_?-?out|(?:^|[=&_])404\b", re.I)
_SIGN_IN = re.compile(r"/(?:log-?in|sign-?in|sso)(?:[/.]|$)|^/auth(?:enticate)?/?$", re.I)
_FIRST_PAGE = {"overview", "introduction", "intro", "getting-started", "get-started", "welcome", "amp", "amphtml", "comments", "latest", "readme"}
_WORD = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]|[^\W\u3040-\u30ff\u3400-\u9fff]+")  # Chinese and Japanese have no spaces


def asks_about_cookies(asked: str, final: str) -> bool:
    """The site sent the reader to its cookie question instead of the page that was asked for."""
    host = (urlsplit(final).hostname or "").lower()
    return bool(_COOKIE_PAGE.match(host)) and host != (urlsplit(asked).hostname or "").lower()


def looks_like_challenge(markdown: str, status: int | None = None) -> bool:
    """A short page that asks the reader to prove they are human."""
    # What came with an error is HTML. A page that is gone may be about such questions.
    title = re.search(r"<title[^>]*>([^<]*)", markdown[:3000]) if status in (403, 429, 503) else None
    if title and CHALLENGE_HINTS.search(title[1]):
        return True
    if status is None or status < 400:  # a shop or a blog can have such a question in its form
        words = len(_WORD.findall(markdown))
        return words < 150 and bool(CHALLENGE_HINTS.search(markdown)) or words < 500 and bool(_ASKS_FIRST.match(markdown))
    return len(markdown) < 3000 and bool(CHALLENGE_HINTS.search(markdown))


@dataclass(frozen=True)
class Want:
    """What the caller asked for, besides the URL."""
    raw: bool = False  # keep menus, footers and sidebars
    selector: str | None = None  # CSS selector: only this part of the page
    wait_for: str | None = None  # browser: CSS selector to wait for before reading
    keep_hidden: bool = False  # bypass checks
    drop_hidden: bool = False  # omit matches instead of quoting them
    why: bool = False  # list the parts that were left out, with the reason
    images: bool = False  # write the pictures of the page as ![description](address)
    keep: tuple[str, ...] = ()  # keep the parts with one of these words in the reason or tag

    def __post_init__(self):
        if self.keep_hidden and self.drop_hidden:
            raise ValueError("keep_hidden and drop_hidden cannot both be true")


def _keep_words(keep) -> tuple[str, ...]:
    words = [keep] if isinstance(keep, str) else list(keep or ())
    if len(words) > 20 or any(not isinstance(w, str) or len(w) > 100 for w in words):
        raise ValueError("keep must be at most 20 words of at most 100 characters")
    return tuple(w.strip() for w in words if w.strip())


_STATUS_IN_ERROR = re.compile(r"HTTP (\d{3})")


def _short_error(e: Exception) -> str:
    text = str(e).strip()
    return text.splitlines()[0][:300] if text else type(e).__name__


def error_status(error: str | None) -> int | None:
    m = _STATUS_IN_ERROR.search(error or "")
    return int(m.group(1)) if m else None


def _declared_charset(ctype: str) -> str | None:
    m = re.search(r"charset=([\w.:-]+)", ctype or "")
    return m.group(1).strip("'\"") if m else None


def file_page(url: str, body: bytes, kind: str, charset: str | None = None) -> Page:
    """A Page for anything that is not an HTML page (PDF, Office, EPUB, JSON, CSV, feeds, text)."""
    if kind == "pdf":
        return _pdf_page(url, body)
    if kind.startswith("unsupported:"):
        return Page(url=url, ok=False, mode="file",
                    error=f"{kind.split(':', 1)[1]} files are not supported; save it as .docx, .pptx or .xlsx")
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


def _pdf_page(url: str, body: bytes) -> Page:
    """A PDF as Markdown, page by page."""
    from .pdf import SCANNED, Locked, read_pdf

    try:
        found = read_pdf(body)
    except Locked as e:
        return Page(url=url, ok=False, mode="pdf", status=200, error=str(e))
    except Exception as e:
        return Page(url=url, ok=False, mode="pdf", status=200, error=f"could not read the PDF: {e}"[:300])
    if not found.text:
        return Page(url=url, ok=False, mode="pdf", status=200, title=found.title,
                    error=SCANNED if found.scanned and not found.note else "the PDF has no text that can be read")
    page = Page(url=url, ok=True, mode="pdf", status=200, title=found.title, markdown=found.text, chars=len(found.text), note=found.note or "")
    page.plain_text = not found.layout
    return page


def _site_key(parts) -> tuple[str, int | None]:
    default = {"http": 80, "https": 443}.get(parts.scheme)
    try:
        port = parts.port
    except ValueError:
        port = None
    return (parts.hostname or "").lower(), (None if port == default else port)


def same_site_links(html: str, base_url: str) -> dict[str, str]:
    """Links on the page (menus included) that stay on the same host, at most MAX_LINKS, with their text."""
    import lxml.html

    if not html.strip():
        return {}
    try:
        found = [(a.get("href"), a) for a in lxml.html.fromstring(html).xpath("//a[@href]")]
    except Exception:
        return {}
    return _on_same_site(found, base_url)


_MD_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,}).*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)", re.M | re.S)
_MD_CODE = re.compile(r"(?<!`)(`+)(?!`)[^\n]*?(?<!`)\1(?!`)")
_MD_IMAGE = re.compile(r"!\[[^\[\]\n]*\]\([^()\n]*(?:\([^()\n]*\)[^()\n]*)*\)")  # never past the next opening bracket: no second look at a text
_MD_LINK = re.compile(r"\]\(\s*<?((?:[^\s()<>]|\([^\s()<>]*\))+)|^ {0,3}\[[^\]\n]+\]:\s*<?([^\s>]+)"
                      r"|<(https?://[^\s<>]+)>", re.M)


def markdown_links(text: str, base_url: str) -> dict[str, str]:
    """same_site_links() for a page the site sent as Markdown. Links inside code are left out."""
    from html import unescape

    for pattern in (_MD_FENCE, _MD_CODE, _MD_IMAGE):
        text = pattern.sub("", text)
    found = ((re.sub(r"\\([_*()~&#-])", r"\1", unescape(next(filter(None, m.groups())))), text[max(0, m.start() - 200):m.start()].rpartition("[")[2]
              if m[1] else "") for m in _MD_LINK.finditer(text))
    return _on_same_site(found, base_url)


_SPHINX = re.compile(r"""<script\b[^<>]{0,300}?\bsrc=["']([^"'<>]{0,300}?)_static/documentation_options\.js""")
_MKDOCS = re.compile(r"""<script\b[^<>]{0,300}?\bid=["']?__config\b[^<>]{0,300}>\s{0,99}\{[^<]{0,5000}?"base"\s*:\s*"([^"<]*)"|<script\b[^<>]{0,300}?\bsrc=["']([^"'<>]{0,300}?)search/main\.js""")


_MDBOOK = re.compile(r"""\bpath_to_searchindex_js\s*=\s*["']([^"']+)|<script\b[^<>]{0,300}?\bsrc=["']([^"'<>]{0,300}?searchindex[^"'<>]{0,99}?\.js)""")


def _join(url: str, part: str) -> str:
    """The address a page's code leads to, or "" when it is none, such as "https://[tenant]/search"."""
    from urllib.parse import urljoin

    try:
        whole = urljoin(url, part)
        return whole if urlsplit(whole).netloc else ""
    except ValueError:
        return ""


def search_file(html: str, url: str) -> str:
    """The file with the words of all pages that the search box of a docs site loads (Sphinx, MkDocs, mdBook), or ""."""
    if m := _SPHINX.search(html):
        return _join(url, m[1] + "searchindex.js")
    if m := _MKDOCS.search(html):
        base = m[1] if m[1] is not None else m[2]
        return _join(url, (base.rstrip("/") + "/" if base else "") + "search/search_index.json")
    if m := _MDBOOK.search(html):
        return _join(url, m[1] or m[2])
    return ""


def search_page(html: str, url: str) -> str:
    """The address of the site's own search, up to the words to look for, or "". Only a plain search form that
    leads to an address on the same site."""
    from urllib.parse import quote, urlencode

    import lxml.html

    if not re.search(r"<form\b", html, re.I):
        return ""
    try:
        forms = lxml.html.fromstring(html).forms
    except Exception:
        return ""
    for form in forms:
        boxes = [i for i in form.xpath('.//input[@name]') if (i.get("type") or "text").lower() in ("text", "search")]
        if len(boxes) != 1 or (form.get("method") or "get").lower() != "get" or not form.get("action"):
            continue
        if boxes[0].get("type") != "search" and form.get("role") != "search" and "search" not in form.get("action").lower():
            continue
        fixed = [(i.get("name"), i.get("value") or "") for i in form.xpath('.//input[@name][@type="hidden"]')]
        where = _join(url, form.get("action")).split("#")[0].split("?")[0]
        if urlsplit(where).netloc.lower() == urlsplit(url).netloc.lower() and where.startswith("http"):
            return where + "?" + (urlencode(fixed) + "&" if fixed else "") + quote(boxes[0].get("name")) + "="
    return ""


def _on_same_site(found, base_url: str) -> dict[str, str]:
    """The addresses on this site and the first words each is linked with."""
    from urllib.parse import urljoin

    site = _site_key(urlsplit(base_url))
    out: dict[str, str] = {}
    for href, said in found:
        try:
            url = urljoin(base_url, str(href).strip()).split("#")[0]
            parts = urlsplit(url)
        except ValueError:
            continue  # "http://[broken"
        if parts.scheme in ("http", "https") and _site_key(parts) == site and not out.get(url):
            if url not in out and len(out) >= MAX_LINKS:
                break
            out[url] = " ".join((said if isinstance(said, str) else said.text_content()).split())[:200]
    return out


def converted_with_menus(headers, text: str) -> bool:
    """Markdown the host made from the whole web page, menus included.

    Read the Docs does this for every project it hosts. In the HTML of the same page the
    menus can be told from the text.
    """
    return "x-rtd-project" in headers or text.lstrip().startswith("[Skip to ")


_FRONT_MATTER = re.compile(r"---\n(.{0,20000}?)\n---\n", re.S)
_CDN_KEYS = {"title", "description", "image"}


def converted_by_cdn(headers, text: str) -> bool:
    """Markdown that Cloudflare made from the whole web page, on the fly, for sites that turned this on.

    It holds the menus, the footer and the page's data for search engines. It starts with the title,
    the description and the picture of the page and nothing else; Markdown by the site says more."""
    front = _FRONT_MATTER.match(text.lstrip())
    if not front or "cloudflare" not in headers.get("server", "").lower():
        return False
    return set(re.findall(r"(?m)^([\w-]+):", front[1])) <= _CDN_KEYS


def led_elsewhere(asked: str, final: str, text: str = "") -> str:
    """What to say when an address leads to a page above the one that was asked for, or to a sign-in page.
    text: the beginning of the page that came."""
    def steps(url: str) -> list[str]:
        parts = [part.lower() for part in urlsplit(url).path.split("/") if part]
        return [part for part in parts if not re.fullmatch(r"(?:index|default|home)(?:\.\w+)?", part)]

    wanted, got = steps(asked), steps(final)
    if _SIGN_IN.search(urlsplit(final).path) and not _SIGN_IN.search(urlsplit(asked).path):
        return f"the site sent the reader to a sign-in page, {final}; this is not the page that was asked for"
    if _EXPIRED.search(urlsplit(final).query) and not _EXPIRED.search(urlsplit(asked).query):
        return f"the address now leads to {final}; what was asked for may be gone"
    if len(got) < len(wanted) and wanted[:len(got)] == got and len(wanted[-1]) > 5 and wanted[-1] not in _FIRST_PAGE and not urlsplit(final).query:
        return f"the address now leads to {final}, a page above the one that was asked for, which may be gone"
    # "eight-principles-of-great-design" led to "clients/js": none of the words is left.
    named = re.sub(r"\.\w+$", "", wanted[-1]) if wanted else ""
    words = [word for word in re.split(r"[-_+]|%20", named) if len(word) > 3]
    if (len(words) > 2 or words == [named] and len(named) > 15) and re.fullmatch(r"[^\W\d]+", max(words, key=len)) \
            and not any(word in urlsplit(final).path.lower() for word in words) and 2 * sum(word in text.lower() for word in words) <= len(words):
        return f"the address now leads to {final}, which may be about something else"
    return ""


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


def content_markdown(source, url: str = "") -> str:
    """Markdown of HTML that is all content: a Word file, a chapter of an EPUB, one part of a page."""
    import lxml.html

    from .writer import Writer

    root = source
    if isinstance(source, str):
        if not source.strip():
            return ""
        doc = lxml.html.fromstring(_XML_DECL.sub("", source))
        body = doc.find(".//body")
        root = doc if body is None else body
    square_tables(root)
    return Writer(url).write(root)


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


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\ufffe\uffff]|&#(?:0*(?:[0-8]|1[14-9]|2\d|3[01])|[xX]0*(?:[0-8bBeEfF]|1[0-9a-fA-F]));")  # not allowed in a page; XML tools refuse them


_SLOT = re.compile(r"(<template\b[^>]*?\s)#(?=[a-z])", re.I)  # Vue's short form; the parser on Windows drops such a name


_HEAD_PART = re.compile(
    r"\s+|<!--.*?-->|<!doctype[^>]*>|<\?[^>]*>|</?(?:html|head)\b[^>]*>|<(?:meta|link|base)\b[^>]*>|</(?:meta|link|base)>|"
    r"<(title|style|script|noscript|template)\b.*?</\1\s*>", re.I | re.S)


def _open_body(html: str) -> str:
    """The page with its <body> tag, which a page may leave out: the parser takes <main> and <article> for a part of
    the head then."""
    if re.search(r"<(?:body|frameset)\b", html, re.I):
        return html
    at = 0
    while part := _HEAD_PART.match(html, at):
        at = part.end()
    return f"{html[:at]}<body>{html[at:]}"


def _prepare_html(html: str, keep_all: bool, keep_hidden: bool = False, *, browser: bool = False,
                  selector=None, drop_hidden: bool = False) -> tuple[str, list[dict] | None, list[str]]:
    """The page without banners and, when asked, without hidden text that reads like instructions; and what was found of it.

    browser: html is what hidden.VISIBILITY_JS returned, with notes about how each element looks."""
    found = None
    notes = []
    html = _open_body(_CONTROL.sub("", html.replace("\f", " ")))
    html = typed_code(open_scripts(mend(_SLOT.sub(r"\1v-slot:", html))))
    if browser and drop_hidden:
        html = drop_overlays(html)  # what is left decides how much of the page the hidden text is
    if not keep_hidden:
        try:
            html, found = drop_hidden_html(html, browser=browser, notes=notes, selector=selector,
                                           remove=drop_hidden, protect_content=True)
        except Exception:
            found, notes = [], [SKIPPED]
    if browser:
        html = forget_looks(html if drop_hidden else drop_overlays(html))
    if not keep_all:
        html = drop_consent_banners(html)
    return html, found, notes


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
    """github.com/o/r/blob/ref/path -> raw.githubusercontent.com/o/r/ref/path for text files and notebooks.
    Colab and nbviewer show notebooks that are on GitHub."""
    m = re.match(r"^https://(?:github\.com|colab\.research\.google\.com/github|nbviewer\.(?:jupyter\.)?org/github)/([^/]+)/([^/]+)/blob/(.+)$", url)
    if not m:
        return None
    path = m.group(3).split("#")[0].split("?")[0]
    if re.search(r"\.(png|jpe?g|gif|webp|ico|pdf|zip|gz|mp4|mov)$", path, re.I):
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


# In a page from the browser this is text, tags and all, and trafilatura would print it
_UNREAD = re.compile(r"<noscript\b[^>]*>(?:(?!</noscript)[^<])*&lt;(?:(?!</noscript)[^<])*</noscript\s*>", re.I)


_FOLDED = re.compile(r"(?m)^\W*(\d[\d,]*) remaining items\W*$")


def extract_main(html: str, url: str | None = None, wide: bool = False) -> str:
    """The page's main content as Markdown, found by trafilatura.

    The strict reading (the default) drops anything doubtful; the wide one keeps it.
    fuller_reading() says which of the two is used. Scores are in benchmarks/RESULTS.md.
    """
    if not html.strip():
        return ""
    import trafilatura

    html = _infobox_after_intro(_EMPTY_ANCHORS.sub("", _EDIT_LINKS.sub("", _UNREAD.sub("", html))))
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


# https://example.com/2026/12/27/name, /blog/name-of-the-story, https://news.example.com/name-of-the-story
_STORY_ADDRESS = re.compile(
    r"/(?:19|20)\d\d[/-](?:0?[1-9]|1[012])\b|/(?:blogs?|news|articles?|posts?|story|stories|magazine|insights|guides?|opinion|press"
    r"|recipes?)/[^/?#]{12,}|//(?:blog|news)\.[^/]+/[^?#]*\w-\w+-\w", re.I)


# The front page of a site, a category, a shop: many stories or things, whatever the page calls itself.
_INDEX_ADDRESS = re.compile(
    r"https?://[^/?#]+/?(?:[?#]|$)|https?://[^?#]*/(?:categor(?:y|ies)|tags?|genres?|collections?|archives?|search|shop)(?:/[^?#]*)?(?:[?#]|$)"
    r"|https?://[^?#]*/(?:blogs?|news|articles|stories|posts)/?(?:[?#]|$)"
    r"|https?://[^?#]*/(?:19|20)\d\d(?:/(?:0?[1-9]|1[012])(?:/[0-3]?\d)?)?/?(?:[?#]|$)"  # all of a year, a month, a day
    r"|https?://[^/?#]+/blogs/[^/?#-]+(?:-[^/?#-]+)?/?(?:[?#]|$)", re.I)  # a blog of a Shopify shop
_PRODUCT = re.compile(r"^https?://[^?#]*/products?/[^/?#]|<meta[^>]{0,80}[\"'](?:product|og):price:amount[\"']", re.I)
_A_STORY = re.compile(r"<meta\b[^>]*og:type[^>]*\barticle\b", re.I)
_BUY = re.compile(r"add[\s_-]?to[\s_-]?(?:cart|bag|basket|trolley)|in den (?:waren|einkaufs)korb|ajouter au panier|a[ñn]adir (?:al carrito|a la cesta)"
                  r"|aggiungi al carrello|adicionar ao carrinho|in winkelwagen|カートに入れる|加入购物车|加入購物車", re.I)
_FORUM_ADDRESS = re.compile(
    r"//[^/]*forum|//(?:[\w-]+\.)?(?:community|discuss|answers|boards?)\.|/(?:forums?|threads?|topics?|t|comments|discussions?|questions?|showthread|viewtopic"
    r"|community|answers)(?:[/.?-]|$)", re.I)
_FORUM_PAGE = re.compile(
    r"""["'/](?:DiscussionForumPosting|QAPage)["']|content=["'](?:Discourse|phpBB|vBulletin|XenForo|NodeBB|Flarum|MyBB|Invision|Vanilla|Question2Answer)\b""", re.I)


def looks_like_forum(html: str, url: str) -> bool:
    """Forums date and sign their pages like articles, but the replies are content too."""
    return bool(_FORUM_ADDRESS.search(url) or _FORUM_PAGE.search(html[:400_000]))


_PRICE = re.compile(r"(?:[$€£¥₹₽₩]|\b(?:CHF|Fr\.|EUR|USD|GBP|Rs\.?|Rp\.?))\s?\d[\d.,]*|\d[\d.,]*\s?(?:[€₽₩円]|EUR|USD|CHF|kr\b|zł|Kč)")


def _facts(text: str) -> set[str]:
    """Prices, rows of tables and lines of code."""
    fences = re.findall(r"^\s*```[^\n]*\n(.*?)^\s*```", text, re.M | re.S)
    lines = [line for line in text.split("\n") if line.lstrip().startswith("|")] + [line for f in fences for line in f.split("\n")]
    return {re.sub(r"\W+", "", found) for found in _PRICE.findall(text) + lines} - {""}


_PERSON = re.compile(r"\[([^\]\n]{2,40})\]\([^)\s]*/(?:users?|members?|profiles?|people|u|author)[/.?=-][^)\s]*\)", re.I)


def _loses(text: str, shorter: str, article: str, story: bool) -> bool:
    """True when another reading of the page is without the prices of what is sold, the names of those who wrote, or most
    of the article. The model in learned.py was taught by people who did not always mark these."""
    prices, people = set() if story else set(_PRICE.findall(text)), set(_PERSON.findall(text))
    for found in (prices, people if len(people) > 2 else ()):
        if sum(one in shorter for one in found) < .5 * len(found):
            return True
    words = Counter(learned.words(article))
    return words.total() > 150 and (words & Counter(learned.words(shorter))).total() < .3 * words.total()


def _in_tables(text: str) -> int:
    """How many letters stand in tables. A line of a cell may begin without the sign."""
    return sum(len(part) for part in text.split("\n\n") if part.lstrip().startswith("|") or part.rstrip().endswith("|"))


def _article_lost(reading, article: str, marked: bool = True) -> bool:
    """True when the article reader kept too little of a page that calls itself an article: a page
    of links to stories, a gallery, a story set in cards."""
    if article.count("\n|") + article.startswith("|") and _in_tables(article) > max(.5 * len(article), 3 * _in_tables(reading.markdown)):
        return True  # it pressed the story into the cells of a table
    if not marked and _facts(reading.markdown) - _facts(article):
        return True  # only the address speaks of a story
    found, all_of_it = _prose(article), _prose(reading.markdown)
    if reading.listing:
        blocks = [b.split() for b in article.split("\n\n") if not b.startswith(("|", "-", "#", "```"))]
        titles = len(re.findall(r"^#", reading.markdown, re.M))
        return sum(len(b) for b in blocks if len(b) > 19) < 5 * titles  # a story has more to say under each title
    return all_of_it > (4 if marked and found >= 60 else 2) * found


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


def read_page(html: str, url: str, hidden: bool = False, keep: tuple[str, ...] = (), story: bool = False,
              article: str | None = None):
    """The content of the page as regions.py finds it; None when the page cannot be read that way."""
    import lxml.html

    try:
        reading = regions.read(lxml.html.fromstring(_XML_DECL.sub("", html)), url, hidden, keep, story, article)
    except (Exception, RecursionError):
        return None
    return reading if reading.markdown else None


def read_part(html: str, selector: str, url: str) -> str:
    """Markdown of the parts of a page that a CSS selector finds."""
    import lxml.html

    doc = lxml.html.fromstring(_XML_DECL.sub("", html))
    hits = doc.cssselect(selector)
    chosen = set(hits)
    return "\n\n".join(filter(None, (content_markdown(el, url) for el in hits
                                     if not any(up in chosen for up in el.iterancestors()))))


def _left_out(reading, text: str) -> list[dict]:
    """What is on the page and not in the text: the largest parts first."""
    dropped = reading.dropped
    if text != reading.markdown:  # the article reader chose the text
        have = re.sub(r"\W+", "", text)

        def is_in(sample: str) -> bool:
            words = re.findall(r"\w+", sample)
            pieces = ["".join(words[n:n + 5]) for n in range(max(len(words) - 4, 1))]
            return bool(words) and 2 * sum(piece in have for piece in pieces) > len(pieces)

        dropped = [d for d in dropped if not is_in(d.sample)]
    out = [{"reason": d.reason, "where": d.where, "chars": d.chars, "text": "" if d.reason == "hidden" else d.text}
           for d in dropped]
    if text != reading.markdown:
        rest = [b for b in reading.markdown.split("\n\n") if len(b) > 20 and re.sub(r"\W+", "", b)[:200] not in have]
        if rest:
            out.append({"reason": "outside the article", "where": "", "chars": sum(map(len, rest)),
                        "text": " ".join(rest[0].split())[:80]})
    return sorted(out, key=lambda d: -d["chars"])


def rest_of_article(html: str, text: str, reading: str) -> str:
    """See gaps.put_rest()."""
    import lxml.html

    try:
        return put_rest(text, reading, lxml.html.fromstring(_XML_DECL.sub("", html)))
    except Exception:
        return text  # as the article reader has it


def page_says(html: str, text: str, title: str, only_frame: bool) -> tuple[str | None, bool]:
    """What a reader has to know about the page: that it is none, or that the text stops early; and whether
    the text is no more than the frame around it."""
    import lxml.html

    size = len(letters(text))
    if size < 1500 and says_gone(title):  # an article about the error is longer
        return f"the site calls this page \"{' '.join(title.split())}\"; what was asked for may be gone", only_frame
    try:
        doc = lxml.html.fromstring(_XML_DECL.sub("", html))
        only_frame = only_frame or only_frame_left(text, doc)
        wall = walled(doc)
    except Exception:
        wall = ""
    if wall:
        return f"the page says \"{wall}\", so the text may stop early", only_frame
    if size < 1500 and _FOR_SUBSCRIBERS.search(html):  # says that the site has a paywall, not that it stands here
        return "the site marks this page as one for subscribers, so the text may stop early", only_frame
    return None, only_frame


def stated_pieces(html: str, text: str) -> list[str]:
    """What the page tells programs it is about, see gaps.stated(). A page with little text, such as a video's,
    says it in its description."""
    if "ld+json" not in html:
        return []
    import lxml.html

    try:
        items = json_ld(lxml.html.fromstring(_XML_DECL.sub("", html)))
    except Exception:
        return []
    pieces = stated(items)
    if len(pieces) < 3 and _prose(text) < 300:
        said = max((letters(html_unescape(str(item.get("description") or ""))) for item in items), key=len, default="")
        return [said] if len(said) >= 80 else []
    return pieces if len(pieces) >= 3 else []


def whole_page(html: str, url: str, menus: bool = True) -> str:
    """Everything on the page as Markdown, with menus and footers or without."""
    import lxml.html

    return regions.read_all(lxml.html.fromstring(_XML_DECL.sub("", html)), url, menus)


def page_title(html: str) -> str:
    import lxml.html

    try:
        doc = lxml.html.fromstring(_XML_DECL.sub("", html))
    except Exception:
        return ""
    for path in ("//head/title | //title[not(ancestor::svg)]", "//meta[@property='og:title']/@content"):
        for found in doc.xpath(path):
            words = " ".join((found if isinstance(found, str) else found.text_content()).split())
            if words:
                return words
    return ""


def _prose(md: str) -> int:
    """Words outside links."""
    return len(re.findall(r"\w+", _LINKS.sub(" ", md)))


_XML_DECL = re.compile(r"^\s*<\?xml[^>]*\?>", re.I)


_ENOUGH = 250  # characters; an extract below this has lost most of the page


def choose_content(article_md: str, reading_md: str, whole, is_article: bool, long_doc: bool = False) -> str:
    """Pick the best Markdown for the page.

    Articles: the article extractor wins (it is far more precise).
    Other pages (docs indexes, app listings, product pages): the extractor tends
    to drop link lists and side facts, so the page as regions.py reads it wins when it
    holds clearly more text. whole() gives everything on the page.
    """
    article_md, reading_md = article_md.strip(), reading_md.strip()
    if long_doc:
        raw_md = whole().strip()
        return reading_md if len(reading_md) > 0.5 * len(raw_md) else raw_md
    if not is_article and len(reading_md) > 1.6 * len(article_md) and len(reading_md) >= _ENOUGH:
        return reading_md
    return article_md if len(article_md) >= _ENOUGH else whole().strip()


# The empty element a JavaScript app fills: <div id="root"></div>, <app-root></app-root>.
_EMPTY_ELEMENT = re.compile(r"<(div|main|section|app-root)\b([^<>]*)>\s*</\1>", re.I)
_MOUNT_ID = re.compile(
    r"""(?:^|\s)id\s*=\s*["']?(?:root|app|application|main|content|__next|__nuxt|___gatsby|"""
    r"""react-root|svelte|q-app)(?:["'\s/]|$)""", re.I)
_SCRIPT = re.compile(r"<script\b([^<>]*)>", re.I)
_DATA_SCRIPT = re.compile(r"""type\s*=\s*["']?(application/(ld\+)?json|speculationrules)""", re.I)
_PARAGRAPH = re.compile(r"<p\b[^<>]*>([^<]{80,})", re.I)


def short_page_kind(html: str, text: str, only_frame: bool = False) -> str:
    """What a page with little text is: "complete" (nothing suggests that more is coming),
    "shell" (an app that draws its content with JavaScript) or "unsure".
    only_frame: no content was found, so a paragraph in the page is one of the menus or the footer."""
    if not any(not _DATA_SCRIPT.search(m.group(1)) for m in _SCRIPT.finditer(html)):
        return "complete"
    mount = any(m.group(1).lower() == "app-root" or _MOUNT_ID.search(m.group(2)[:500])
                for m in _EMPTY_ELEMENT.finditer(html))
    if mount or JS_SHELL_HINTS.search(html) or JS_SHELL_HINTS.search(text):
        return "shell"
    if only_frame:
        return "unsure"
    words = " ".join(re.findall(r"\w+", text))  # the footer may hold the only paragraph of the page
    told = (" ".join(re.findall(r"\w+", html_unescape(m.group(1)))[:8]) for m in _PARAGRAPH.finditer(html))
    return "complete" if any(start and start in words for start in told) else "unsure"


def is_overview(text: str, url: str) -> bool:
    """Whether a text is mainly a list of the pages below its own address, as the first page of a chapter is.
    Such a text is short and complete."""
    own = urlsplit(url)
    folder = re.sub(r"[^/]*\.\w+$", "", own.path).rstrip("/") + "/"
    if folder == "/":
        return False
    linked = {(to.netloc, to.path.rstrip("/")) for to in map(urlsplit, re.findall(r"\]\((https?://[^()\s]+)", text))}
    linked.discard((own.netloc, own.path.rstrip("/")))
    below = sum(host == own.netloc and path.startswith(folder) for host, path in linked)
    return below >= 3 and below > len(linked) / 2


PLAIN = ("text", "json", "csv", "tsv")  # not Markdown: "handlers[name](event)" is no link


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


def _by_question(page: Page, question: str, limit: int | None, words: tuple[str, ...] = ()) -> Page:
    """A copy of page holding only the passages that answer the question, unchanged."""
    from . import passages as ps

    if not page.ok:
        return page
    limit = limit or ps.ENOUGH
    text, copies = _without_copies(page)
    total = len(page.markdown)
    if len(text) <= limit:
        chosen, shown, sure = [], text, None
    else:
        ranked = ps.rank(text, question, page.title, headings=not page.plain_text and page.mode not in PLAIN, words=words)
        sure = ps.sure(ranked, question, [text])
        chosen = ps.pick(ranked, limit, [text]) if ranked else []
        shown = ps.show(text, chosen, page.title or "")
    if copies and shown:
        shown += "\n\n" + copies
    return replace(page, markdown=shown, chars=len(shown), total_chars=total, answered=sure,
                   passages=[{"heading": p.path, "start": p.start, "chars": p.end - p.start} for p in chosen])


def _check_question(question: str | None, section: str | None, outline: bool, start: int) -> str | None:
    if question is None:
        return None
    if not isinstance(question, str) or not question.strip() or len(question) > 1000:
        raise ValueError("question must be text of at most 1,000 characters")
    if outline:
        raise ValueError("question and outline cannot be used together")
    if start:
        raise ValueError("question looks at the whole page; leave start out")
    return question.strip()


def _check_words(words) -> tuple[str, ...]:
    """The words a caller expects near the answer; a text is split at its commas."""
    words = words.split(",") if isinstance(words, str) else words or ()
    return tuple(w.strip()[:60] for w in words if isinstance(w, str) and w.strip())[:10]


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

    # A "# line" in a plain text file or data is a comment or a number sign, not a heading.
    if page.plain_text or page.mode in PLAIN:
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
        self._client = None  # httpx.AsyncClient, created on first use
        self._browser: Browser | None = None
        self._browser_lock = asyncio.Lock()
        self._browser_slots = asyncio.Semaphore(self.settings.max_browser_pages)
        self._read_slots = asyncio.Semaphore(self.settings.max_concurrent)
        self._busy = 0
        self._last_browser_use = 0.0
        self._reaper: asyncio.Task | None = None
        # origin -> (fetched at, parser or None when robots.txt could not be read)
        self._html_hosts: set[str] = set()  # asked for HTML, see converted_by_cdn()
        self._docs_hosts: set[str] = set()  # asked for HTML, see converted_with_menus()
        self._robots: OrderedDict[str, tuple[float, Robots | bool]] = OrderedDict()
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._host_last: dict[str, float] = {}
        self._cache: OrderedDict = OrderedDict()  # (url, mode, Want) -> (time, Page)
        self._places: dict = {}  # the pages of the sites asked last, see ask.py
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
        if self._browser is not None:
            await self._browser.close()
        if self._client is not None:
            await self._client.aclose()
        self._browser = self._client = None

    @property
    def browser_open(self) -> bool:
        return self._browser is not None and self._browser.alive

    def _new_browser(self, pictures: bool = False) -> Browser:
        proxy = None
        if not self.settings.allow_private_hosts:
            fake_ok = self.settings.allow_fake_ip
            proxy = PublicProxy(_resolve, lambda address: is_private_ip(address, fake_ok))
        return Browser(self.settings.user_agent, pictures=pictures, proxy=proxy)

    async def _get_browser(self) -> Browser:
        async with self._browser_lock:
            if self._browser is not None and not self._browser.alive:
                await self._browser.close()  # it crashed or somebody ended it
                self._browser = None
            if self._browser is None:
                self._browser = await self._new_browser().start()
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
            rules: Robots | bool = True
            try:
                r, body = await self._download(origin + "/robots.txt", 10,
                                               max_bytes=MAX_ROBOTS_BYTES, retry=False)
                if r.status_code in (401, 403):
                    rules = False
                elif r.status_code < 400:
                    rules = Robots(body.decode("utf-8", "replace"), self._robots_token)
            except Exception:
                pass  # robots.txt unreachable: treat as allowed
            self._robots[origin] = (time.monotonic(), rules)
            self._robots.move_to_end(origin)
            while len(self._robots) > MAX_CACHED_SITES:
                self._robots.popitem(last=False)
        rules = self._robots[origin][1]
        return rules if isinstance(rules, bool) else rules.allows(url)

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
    def _to_page(html: str, page_url: str, mode: str, want: Want, *, status: int | None = None,
                 found: list[dict] | None = None, notes: list[str] | None = None, docs: bool = False) -> Page:
        raw, selector, keep = want.raw, want.selector, want.keep
        keep_hidden, drop_hidden = want.keep_hidden, want.drop_hidden
        base = page_url if page_url.startswith(("http://", "https://")) else ""  # links in a file stay as they are
        if selector and not _selector_matches(html, selector):
            return Page(url=page_url, ok=False, mode=mode, status=status,
                        error=f"nothing on the page matches the selector {selector!r}")
        if want.images:
            read = functools.partial(Reader._to_page, page_url=page_url, mode=mode, status=status, docs=docs)
            page = read(html, want=replace(want, images=False), found=found, notes=notes)
            marked, pictures = mark_images(html, base, figures=bool(selector)) if page.ok else (html, [])
            if pictures:
                again = read(marked, want=replace(want, images=False, why=False), found=None, notes=notes)
                text = add_pictures(page.markdown, again.markdown, pictures)
                if text == page.markdown and not (selector or raw):
                    text = add_from_whole(text, whole_page(marked, base), pictures)
                page.markdown = text
                page.chars = len(page.markdown)
            return page

        @functools.cache
        def whole() -> str:
            return whole_page(html, base, menus=raw)

        meta = page_metadata(html, page_url)
        # Several stories, a discussion or a thing for sale: the article reader would drop most of it.
        many = looks_like_forum(html, base) or bool(base and _INDEX_ADDRESS.match(base))
        many = many or bool(_PRODUCT.search(base) or _PRODUCT.search(html[:200_000]))
        marked_story = looks_like_article(html) and not many
        story = marked_story or not many and bool(_STORY_ADDRESS.search(base))
        article = "" if raw or selector or keep else no_stray_indents(extract_main(html, base))
        covered = keep_hidden or any(note.startswith("Kept") for note in notes or [])
        reading = None if raw or selector else read_page(
            html, base, hidden=covered, keep=keep, story=story, article=None if keep or covered or SKIPPED in (notes or []) else article)
        if reading and not keep and len(reading.markdown) < regions.LEAST and _prose(whole()) > 1.5 * _prose(reading.markdown):
            reading = None  # a short page, or the wrong part of a long one: show all of it
        only_frame = not (raw or selector) and reading is None
        document = bool(reading and reading.marked and (docs or reading.manual))
        if reading and (keep or document or many or not story):
            text = reading.markdown
        elif selector:
            text = tidy_markdown(read_part(html, selector, base))
        elif raw:
            text = tidy_markdown(whole())
        else:
            text = choose_content(article, reading.markdown if reading else "", whole,
                                  marked_story or reading is not None, long_document_share(html, article))
            if text == article.strip():
                text = fuller_reading(text, no_stray_indents(extract_main(html, base, wide=True)).strip())
                try:
                    text = restore_headings(text, html)
                except Exception:
                    pass  # the text without its headings is still right
            text = tidy_markdown(text)
            if reading and _article_lost(reading, text, marked_story):
                text = reading.markdown
            elif reading:
                text = fill_sections(put_back(rest_of_article(html, text, reading.markdown), reading.markdown), reading.markdown)
            if reading:
                text = put_stated(text, reading.markdown, stated_pieces(html, text))
        if reading and reading.learned and len(reading.markdown) > MIN_CHARS and learned.alike(text, reading.learned) < AGREE \
                and not _INDEX_ADDRESS.match(base) and not _loses(text, reading.learned, article, marked_story):
            text = tidy_markdown(reading.learned)
        left_out = _left_out(reading, text) if want.why and reading else [] if want.why else None
        no_price = False
        if not (raw or selector):
            text = no_empty_offers(once(text), regions.is_offer)
            sold = offer(html)
            if (sold is not None or regions.SOLD_HERE.search(base) and not _A_STORY.search(html)) and text and not has_price(text):
                if sold and sold.get("low"):
                    text = add_line(text, sold)
                else:
                    no_price = bool(_BUY.search(html)) and not (sold and sold.get("free"))
        title = page_title(html)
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
            links=list(links), **meta, hidden=hidden, left_out=left_out,
            url=page_url, ok=bool(text), markdown=text, title=title, mode=mode,
            status=status, chars=len(text), error=None if text else NO_TEXT,
        )
        page.link_words, page.search_file, page.search_page = links, search_file(html, page_url), search_page(html, page_url)
        page.whole_document = bool(document)
        more = _FOLDED.search(text) if urlsplit(page_url).hostname == "github.com" else None
        if more:
            page.note = f"{more[1]} more comments and events of this discussion are behind \"Load more\" and are not in the text"
        page.only_frame = only_frame
        page.no_price = no_price
        page.doubt = bool(reading and reading.there < DOUBT and len(text) < DOUBTED and not _INDEX_ADDRESS.match(base)
                          and not is_overview(text, base))
        if page.ok and not (raw or selector):
            says, page.only_frame = page_says(html, text, title, only_frame)
            page.note = page.note or says
        if keep and reading and not reading.kept and reading.markdown and page.ok:
            page.note = "no part that was left out has one of the words given with keep; ask why=True for the list"
        return page

    def _make_client(self) -> httpx.AsyncClient:
        ctx = ssl.create_default_context(cafile=certifi.where())
        # The certificates of a company's network, named the way other programs expect it
        for name, kind, there in (("SSL_CERT_FILE", "cafile", os.path.isfile), ("SSL_CERT_DIR", "capath", os.path.isdir)):
            if there(place := os.environ.get(name) or ""):
                try:
                    ctx.load_verify_locations(**{kind: place})
                except (ssl.SSLError, OSError):
                    logging.getLogger("pagelamp").warning("%s names no certificate that can be read; it is not used", name)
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
        begun = time.monotonic()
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
            if time.monotonic() - begun > timeout:
                break  # it has had its time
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
        page = await self._fetch_http_once(url, want, timeout, html_only=bool(want.selector) or host in self._html_hosts)
        if page.ok and page.by_cdn:
            await self._wait_turn(url)
            again = await self._fetch_http_once(url, want, timeout, html_only=True)
            if again.ok and len(self._html_hosts) < MAX_CACHED_SITES:
                self._html_hosts.add(host)
            return again if again.ok else page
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
        if asks_about_cookies(url, final):
            return Page(url=url, ok=False, mode="http", status=r.status_code, error=COOKIES_FIRST)
        if r.status_code == 202 and (r.headers.get("x-amzn-waf-action") or b"awsWafCookieDomainList" in body):
            return Page(url=final, ok=False, mode="http", status=r.status_code, error=HUMAN_CHECK)
        kind = kind_of(body, ctype, final)
        if kind != "html":
            if want.selector:
                return Page(url=final, ok=False, mode=kind, status=r.status_code,
                            error="selector works only on web pages")
            page = await asyncio.to_thread(file_page, final, body, kind, _declared_charset(ctype))
            page.status = r.status_code
            if kind == "markdown":
                page.link_words = await asyncio.to_thread(markdown_links, page.markdown, final)
                page.links = list(page.link_words)
                page.with_menus = converted_with_menus(r.headers, page.markdown)
                page.by_cdn = converted_by_cdn(r.headers, page.markdown)
            return page
        html = decode(body, _declared_charset(ctype))
        page = await self._read_html(html, final, "http", want, r.status_code, docs)
        if page.status == 200 and (len(page.markdown) < 3000 or page.only_frame) and not (want.raw or want.selector) and page.short_kind != "complete":
            page.short_kind = short_page_kind(html, page.markdown, page.only_frame)
        page.in_scripts = page.ok and not (want.raw or want.selector) and await asyncio.to_thread(told_by_scripts, html, page.markdown)
        return page

    async def _read_html(self, html: str, url: str, mode: str, want: Want, status: int | None = None, docs: bool = False) -> Page:
        if re.search(r"(?:^|\.)amazon\.", urlsplit(url).hostname or "") and len(html) < 30_000 \
                and _AMAZON_ASKS.search(html) and not want.raw:
            return Page(url=url, ok=False, mode=mode, status=status, error=HUMAN_CHECK)
        if len(html) < 60_000 and _ANUBIS.search(html) or len(html) < 2000 and _SENT_TO_CHECK.search(html):
            return Page(url=url, ok=False, mode=mode, status=status, error=HUMAN_CHECK)
        if video_id(url) and not (want.raw or want.selector):
            try:
                found = await asyncio.to_thread(read_video, html, url)
            except Exception as e:  # YouTube changed its data: the page is read like any other
                logging.getLogger("pagelamp").debug("%s: %s", url, e)
                found = None
            if found:
                page = self._found_page(found, url, mode, status)
                page.short_kind = "complete"
                return page
        html, found, notes = await asyncio.to_thread(
            _prepare_html, html, want.raw or bool(want.selector), want.keep_hidden, browser=mode == "browser",
            selector=want.selector, drop_hidden=want.drop_hidden)
        return await asyncio.to_thread(self._to_page, html, url, mode, want, status=status, found=found, notes=notes, docs=docs)

    async def _fetch_browser(self, url: str, want: Want, timeout: int) -> Page:
        def failed(error: str, status: int | None = None, text: str = "") -> Page:
            return Page(url=url, ok=False, mode="browser", error=error, status=status, markdown=text)

        async with self._browser_slots:
            self._busy += 1
            try:
                browser = await self._get_browser()
                async with browser.tab() as tab:
                    answer = await tab.open(url, timeout)
                    if asks_about_cookies(url, answer.url):
                        if not await tab.decline(timeout) or asks_about_cookies(url, tab.answer.url):
                            return failed("the site asks about cookies before it shows the page, and offers no \"Reject all\"", 200)
                        answer = tab.answer
                    if (answer.status or 200) < 400 and answer.kind and "html" not in answer.kind and not answer.kind.startswith("text/"):
                        return await self._fetch_http(url, want, timeout)  # a PDF or another file
                    if (answer.status or 200) >= 400:
                        words = await tab.run("document.title + '\\n\\n' + (document.body ? document.body.innerText : '')")
                        return failed(f"HTTP {answer.status}", answer.status, str(words or "")[:20_000])
                    if want.wait_for and not await tab.wait_for(want.wait_for, timeout):
                        return failed(f"nothing on the page matched {want.wait_for!r} within {timeout} seconds")
                    html = await tab.run("(() => {" + VISIBILITY_JS + "})()", timeout=max(10, timeout))
                    final = await tab.run("location.href")
                    words = str(await tab.run("document.body ? document.body.innerText : ''") or "").strip()
                    # Scripts that fail can take away the text that the site had sent
                    sent = "" if words else await tab.sent()
                page = await self._read_html(html, final or url, "browser", want, answer.status or 200) if html else None
                if sent and not (page and page.ok):
                    earlier = await self._read_html(sent, final or url, "http", want, answer.status or 200)
                    if earlier.ok:
                        return replace(earlier, mode="browser")
                if page and not page.ok and looks_like_challenge(words):
                    page.markdown = words
                return page or failed(NO_TEXT, answer.status)
            except NoBrowser:
                return failed(missing())
            except PrivateAddress:
                return Page(url=url, ok=False, mode="blocked", error=PRIVATE_ERROR)
            except Exception as e:
                return failed(_short_error(e))
            finally:
                self._busy -= 1
                self._last_browser_use = time.monotonic()

    async def read(self, url: str, mode: str = "auto", raw: bool = False,
                   max_chars: int | None = None, timeout: int = 30, *, start: int = 0,
                   selector: str | None = None, wait_for: str | None = None,
                   fresh: bool = False, links: bool = True, keep_hidden: bool = False, drop_hidden: bool = False,
                   section: str | None = None, outline: bool = False, why: bool = False,
                   keep: str | list[str] | tuple[str, ...] = (), images: bool = False, question: str | None = None,
                   words: list[str] | tuple[str, ...] = ()) -> Page:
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

        why=True lists in page.left_out the parts of the page that are not in the text, each
        with the reason. keep="footer" (or a list of words) reads the page again with the parts
        that have the word in their reason or tag.

        images=True keeps the pictures of the text as ![description](address).

        question="How do I cancel?" returns only the passages that answer it, in the page's own
        words and in its order, up to max_chars (4,000 when not given); a shorter page comes whole.
        Links come as plain text. page.passages says where each is (start counts in the text read
        with links=False). page.answered is None when it is not certain that they answer, and False
        when no passage fits well and the page may be about something else; the closest passages are returned then too.
        They are found on this machine, in any language.
        With section, only that section is searched. words are other words the answer may use,
        such as ["refund"] for "How do I get my money back?"; they help to find it.
        """
        section = _check_section(section)
        question, words = _check_question(question, section, outline, start), _check_words(words)
        links = links and not question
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
                    drop_hidden=bool(drop_hidden), why=bool(why), keep=_keep_words(keep), images=bool(images))
        page = await self._whole(url, mode, want, timeout, fresh)
        if not links and page.ok:
            text, pictures = lift_images(page.markdown) if images else (page.markdown, [])
            text = put_images(text if page.mode in PLAIN else await asyncio.to_thread(drop_link_targets, text), pictures)
            page = replace(page, markdown=text, chars=len(text), total_chars=len(text))
        if section or outline:
            page = await asyncio.to_thread(_by_section, page, section, outline)
        if question:
            return await asyncio.to_thread(_by_question, page, question, max_chars, words)
        piece = _cut(page, start, max_chars)
        if piece.next_start and not start and not section and not outline:
            found = await asyncio.to_thread(_sections_of, page, _without_copies(page)[0])
            piece.headings_ahead = len([s for s in found if s.number]) if len(found) > 2 else 0
        return piece

    async def _whole(self, url: str, mode: str, want: Want, timeout: int, fresh: bool = False) -> Page:
        """The whole page, from memory if it was read within the last minutes."""
        key = (url.strip(), mode, want)
        page = None if fresh else self._cache_get(key)
        if page is None:
            # A long list is read a few pages at a time; the timeout counts from
            # when a page's turn comes, not from when it was queued.
            async with self._read_slots:
                page = await self._read(url, mode, want, timeout)
            if page.ok:
                self._cache_put(key, page)
        return page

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


    async def _from_its_own_place(self, url: str, want: Want, timeout: int) -> Page | None:
        """The content from the place where the site keeps it for programs: the raw file of a page on
        GitHub, or what sites.py knows. None: read the page itself."""
        raw_url = github_raw_url(url)
        if raw_url:
            if self.settings.respect_robots and not await self.allowed_by_robots(raw_url):
                return None
            await self._wait_turn(raw_url)
            page = await self._fetch_http(raw_url, want, timeout)
            page.url = url
            return page if page.ok else None

        async def get(address: str) -> Got:
            if self.settings.respect_robots and not await self.allowed_by_robots(address):
                raise TryPage
            await self._wait_turn(address)
            try:
                r, body = await self._download(address, timeout)
            except _Blocked:
                raise TryPage from None
            except Exception as e:
                logging.getLogger("pagelamp").debug("%s: %s", address, e)
                raise TryPage from None
            return Got(r.status_code, body, str(r.url), r.headers)

        try:
            found = await read_site(url, get, want.images)
        except NotFound as e:
            return Page(url=url, ok=False, mode="api", error=str(e))
        if found is None:
            return None
        if found.file is not None:
            page = await asyncio.to_thread(file_page, url, found.file, found.kind)
            if not page.ok:
                return None
        else:
            page = Page(url=url, ok=True, mode="api", markdown=found.markdown)
        return await asyncio.to_thread(self._found_page, found, url, page.mode, 200, page)

    async def _video_card(self, url: str, page: Page, timeout: int) -> Page | None:
        """The title and the channel, when YouTube does not show its page to us."""
        address = card_address(url)
        if self.settings.respect_robots and not await self.allowed_by_robots(address):
            return None
        try:
            r, body = await self._download(address, timeout)
            if r.status_code in (400, 404):
                return Page(url=url, ok=False, mode="api", status=r.status_code, error="YouTube has no public video at this address")
            why = page.error or ""
            if page.status == 429 or looks_like_challenge(page.markdown, page.status):
                why = "YouTube asked for a human check before showing its page; PageLamp does not get around these"
            return self._found_page(from_card(json.loads(body), why), url, "api", 200)
        except (httpx.HTTPError, _Blocked, ValueError, KeyError, TypeError, RuntimeError):
            return None

    @staticmethod
    def _found_page(found: Found, url: str, mode: str, status: int | None, page: Page | None = None) -> Page:
        page = page or Page(url=url, ok=True, mode=mode, markdown=found.markdown)
        page.status, page.chars = status, len(page.markdown)
        for name in ("title", "author", "published", "updated", "description", "site_name", "note"):
            setattr(page, name, getattr(found, name) or getattr(page, name))
        page.link_words = markdown_links(page.markdown, url)
        page.links = list(page.link_words)
        return page

    async def _read(self, url: str, mode: str, want: Want, timeout: int) -> Page:
        try:
            url = _normalise(url)
        except ValueError as e:
            return Page(url=url, ok=False, mode="invalid", error=str(e))
        if not (want.raw or want.selector) and (watch := page_of_player(url)):
            page = await self._read(watch, mode, want, timeout)
            page.url = url
            return page
        if not self.settings.allow_private_hosts and \
                await is_private_host(url, self.settings.allow_fake_ip):
            if not await _resolves(url):
                return Page(url=url, ok=False, mode="http",
                            error=f"could not find the site {urlsplit(url).hostname!r}; check the address")
            error = PRIVATE_ERROR + " (use --allow-private for your own machine)"
            if not self.settings.allow_fake_ip and await only_fake_ips(url):
                error = FAKE_IP_ERROR
            return Page(url=url, ok=False, mode="blocked", error=error)
        if mode in ("auto", "http") and not (want.raw or want.selector or want.wait_for):
            page = await self._from_its_own_place(url, want, timeout)
            if page is not None:
                await asyncio.to_thread(self._clean_document, page, want.keep_hidden, want.drop_hidden)
                return page
        if self.settings.respect_robots and not await self.allowed_by_robots(url):
            return Page(url=url, ok=False, mode="robots", error=ROBOTS_ERROR)
        await self._wait_turn(url)

        part = part_to_read(url) if mode == "auto" and not (want.raw or want.selector or want.wait_for or want.keep or want.why) else None
        page = await self._fetch_browser(url, replace(want, selector=part), timeout) if part else None
        if page and page.ok and len(page.markdown) >= MIN_CHARS // 4:
            await asyncio.to_thread(self._clean_document, page, want.keep_hidden, want.drop_hidden)
            return page
        if mode in ("auto", "http"):
            page = await self._fetch_http(url, want, timeout)
            if page.status is None:
                page.status = error_status(page.error)
            # Only a page that loaded but came back nearly empty (a JavaScript app)
            # is worth a browser. Errors, refusals and rate limits are not.
            empty_shell = not page.ok and page.status == 200 and page.error in (NO_TEXT, COOKIES_FIRST)
            thin = empty_shell or (page.ok and (
                ((page.chars < MIN_CHARS or page.only_frame or page.doubt) and page.short_kind != "complete")
                or page.no_price or page.in_scripts
                or (page.chars < 3000 and JS_SHELL_HINTS.search(page.markdown))))
            if mode == "auto" and thin and page.mode == "http" \
                    and not looks_like_challenge(page.markdown, page.status):
                plain, page = page, await self._fetch_browser(url, want, timeout)
                if plain.no_price and (not page.ok or page.chars < plain.chars // 2):
                    page = plain
                    page.note = "this looks like a shop's page, but the text it sends names no price"
                elif plain.in_scripts and (not page.ok or page.chars < plain.chars):
                    page = plain
                    page.note = "scripts write most of this page, and the text it sends without them is short"
                elif plain.ok and (plain.only_frame or plain.doubt) and not page.ok and page.error not in (missing(), HUMAN_CHECK) \
                        and not looks_like_challenge(page.markdown, page.status):
                    page = plain
                    page.note = "this may be only the frame of the page; the browser could not read it either"
                elif page.error == missing() and plain.ok and plain.doubt and plain.chars >= MIN_CHARS and not plain.only_frame:
                    page = plain
                    page.note = NO_CONTENT + "; run `pagelamp setup` once and read it again with the headless browser"
                elif page.error == missing() and plain.ok and (plain.short_kind == "unsure" or plain.only_frame and plain.chars >= MIN_CHARS):
                    # Better a short text with a note than nothing at all.
                    page = plain
                    page.note = ("this short page was read without the headless browser; if something "
                                 "is missing, run `pagelamp setup` once and read it again")
        else:
            page = await self._fetch_browser(url, want, timeout)

        if video_id(url) and not page.ok:
            card = await self._video_card(url, page, timeout)
            if card:
                return card
        if page.status == 429:
            return Page(url=url, ok=False, mode=page.mode, status=429,
                        error="the site says too many requests; wait before trying again")
        if len(page.markdown) < 3000 and DECLARE_HINTS.search(page.markdown):
            return Page(url=url, ok=False, mode=page.mode, status=page.status,
                        error="the site asks automated readers to say who they are; "
                              "add --user-agent \"Your Name you@example.com\"")
        if looks_like_challenge(page.markdown, page.status):
            return Page(url=url, ok=False, mode=page.mode, status=page.status,
                        error=HUMAN_CHECK)
        if not page.ok and page.status in (401, 403):
            page.error = f"the site refused the request (HTTP {page.status})"
        if not page.ok and page.mode == "http":
            page.markdown = ""  # the HTML of an error page
        if page.ok and not page.note and page.doubt and page.short_kind != "complete":
            page.note = NO_CONTENT
        if page.ok and not page.note:
            page.note = led_elsewhere(url, page.url, f"{page.title} {page.markdown[:3000]}")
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
        try:
            url = _normalise(url)
        except ValueError as e:
            return None, str(e)
        if not self.settings.allow_private_hosts and \
                await is_private_host(url, self.settings.allow_fake_ip):
            return None, PRIVATE_ERROR
        if self.settings.respect_robots and not await self.allowed_by_robots(url):
            return None, ROBOTS_ERROR
        await self._wait_turn(url)
        if url.lower().split("?")[0].endswith(".pdf"):
            return None, "this address is a file, not a web page; screenshots work only on pages"
        a_file = "this address is a file, not a web page; screenshots work only on pages"
        async with self._browser_slots:
            browser = self._new_browser(pictures=True)
            try:
                await browser.start()
                async with browser.tab() as tab:
                    answer = await tab.open(url, timeout)
                    if answer.kind and "html" not in answer.kind:
                        return None, a_file
                    if (answer.status or 200) >= 400:
                        return None, f"the site answered HTTP {answer.status}"
                    if looks_like_challenge(await tab.run("document.body.innerText") or "", answer.status):
                        return None, "the site asked for a human check; PageLamp does not get around these"
                    return await tab.picture(), None
            except NoBrowser:
                return None, missing()
            except PrivateAddress:
                return None, PRIVATE_ERROR
            except BrowserError as e:
                return None, a_file if str(e) == "this address is a file" else _short_error(e)
            finally:
                await browser.close()

    async def read_bytes(self, data: bytes, name: str, raw: bool = False,
                         max_chars: int | None = None, start: int = 0,
                         keep_hidden: bool = False, drop_hidden: bool = False,
                         section: str | None = None, outline: bool = False, why: bool = False,
                         keep: str | list[str] | tuple[str, ...] = (), selector: str | None = None, images: bool = False,
                         question: str | None = None, words: list[str] | tuple[str, ...] = ()) -> Page:
        """Read a document you already have (a local file, an upload): HTML, PDF, Office,
        EPUB, JSON, CSV, feeds or text. Nothing is fetched; links in HTML are not followed."""
        section = _check_section(section)
        question, words = _check_question(question, section, outline, start), _check_words(words)
        selector = (selector or "").strip() or None
        want = Want(raw=raw, selector=selector, keep_hidden=keep_hidden, drop_hidden=drop_hidden, why=bool(why), keep=_keep_words(keep), images=bool(images))
        label = name if "://" in name else "file://" + name
        kind = kind_of(data, "", label if "://" in name else "file:///" + name.lstrip("/"))
        if kind == "html":
            html = decode(data)
            page = await self._read_html(html, label, "html", want)
            page.links = []
            page.ok = bool(page.markdown)
            page.error = None if page.ok else page.error if selector else "the file has no readable text"
        else:
            page = await asyncio.to_thread(file_page, label, data, kind)
        await asyncio.to_thread(self._clean_document, page, keep_hidden, drop_hidden)
        if section or outline:
            page = await asyncio.to_thread(_by_section, page, section, outline)
        if question:
            text = page.markdown if page.mode in PLAIN else await asyncio.to_thread(drop_link_targets, page.markdown)
            return await asyncio.to_thread(_by_question, replace(page, markdown=text), question, max_chars, words)
        return _cut(page, start, max_chars)

    async def read_many(self, urls: list[str], **kw) -> list[Page]:  # noqa: D102
        """Read several pages; a URL listed twice is read once."""
        unique = list(dict.fromkeys(urls))
        pages = await asyncio.gather(*(self.read(u, **kw) for u in unique))
        by_url = dict(zip(unique, pages))
        return [by_url[u] for u in urls]
