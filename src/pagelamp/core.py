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
import logging
import os
import re
import time
import urllib.robotparser
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit

os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")
try:  # some Python builds ship an outdated CA file; certifi's list is current
    import certifi

    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
except ImportError:
    pass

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
MIN_CHARS = 400  # below this, auto mode tries the browser
CHALLENGE_HINTS = re.compile(
    r"just a moment\.\.\.|checking your browser|verify you are human|"
    r"are you a robot|captcha|attention required|access denied|"
    r"enable javascript and cookies to continue",
    re.I,
)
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

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Settings:
    max_browser_pages: int = 2
    max_concurrent: int = 4  # pages being read at the same time, all sites together
    browser_idle_seconds: int = 300
    per_host_delay: float = 1.0  # seconds between two requests to the same site
    respect_robots: bool = True
    allow_private_hosts: bool = True  # set False when strangers choose the URLs (hosted use)
    user_agent: str = USER_AGENT


def _normalise(url: str) -> str:
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    return url


def looks_like_challenge(markdown: str, status: int | None) -> bool:
    short = len(markdown) < 3000
    if status in (403, 429, 503) and short:
        return True
    return short and bool(CHALLENGE_HINTS.search(markdown))


def _run_config(timeout: int, browser: bool) -> CrawlerRunConfig:
    extra = {"wait_until": "load", "delay_before_return_html": 2.0} if browser else {}
    return CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        markdown_generator=DefaultMarkdownGenerator(
            content_filter=PruningContentFilterLXML(threshold=0.45, threshold_type="dynamic"),
            options={"ignore_images": True, "body_width": 0},
        ),
        excluded_tags=["nav", "footer", "aside", "form", "script", "style", "noscript"],
        remove_overlay_elements=True,
        page_timeout=timeout * 1000,
        verbose=False,
        **extra,
    )


_STATUS_IN_ERROR = re.compile(r"HTTP (\d{3})")


def _short_error(e: Exception) -> str:
    """Crawl4AI errors carry a code listing; keep the line that says what happened."""
    text = str(e)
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


def same_site_links(html: str, base_url: str) -> list[str]:
    """Every link on the page (menus included) that stays on the same host."""
    from urllib.parse import urljoin

    import lxml.html

    if not html.strip():
        return []
    try:
        hrefs = lxml.html.fromstring(html).xpath("//a/@href")
    except Exception:
        return []
    host = urlsplit(base_url).netloc
    out: dict[str, None] = {}
    for href in hrefs:
        url = urljoin(base_url, str(href).strip()).split("#")[0]
        parts = urlsplit(url)
        if parts.scheme in ("http", "https") and parts.netloc == host:
            out[url] = None
    return list(out)


async def is_private_host(url: str) -> bool:
    """True if the URL points at this machine or a private network (or does not resolve)."""
    import ipaddress
    import socket

    host = urlsplit(url).hostname or ""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False  # let the fetch report the DNS error
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved \
                or ip.is_multicast or ip.is_unspecified:
            return True
    return False


def extract_main(html: str, url: str | None = None) -> str:
    """The page's main content as Markdown, found by trafilatura.

    On the Zyte article-extraction benchmark this scores F1 0.96, against 0.74
    for Crawl4AI's own pruning filter (see benchmarks/ in the repository).
    """
    if not html.strip():
        return ""
    import trafilatura

    try:
        return trafilatura.extract(
            html, url=url, output_format="markdown", favor_precision=True,
            include_links=True, include_tables=True, include_comments=False,
            include_images=False,
        ) or ""
    except Exception:
        return ""


_OG_TYPE = re.compile(
    r"""<meta[^>]+(?:property|name)\s*=\s*["']?og:type["']?[^>]*content\s*=\s*["']?([\w.:-]+)"""
    r"""|<meta[^>]+content\s*=\s*["']?([\w.:-]+)["']?[^>]*(?:property|name)\s*=\s*["']?og:type""",
    re.I)


def looks_like_article(html: str) -> bool:
    m = _OG_TYPE.search(html[:200_000])
    kind = (m.group(1) or m.group(2) or "").lower() if m else ""
    return kind == "article" or bool(re.search(r'"@type"\s*:\s*"(News)?Article|"BlogPosting"', html[:400_000]))


def choose_content(article_md: str, pruned_md: str, raw_md: str, is_article: bool) -> str:
    """Pick the best Markdown for the page.

    Articles: the article extractor wins (it is far more precise).
    Other pages (docs indexes, app listings, product pages): the extractor tends
    to drop link lists and side facts, so the pruned page wins when it holds
    clearly more text.
    """
    article_md, pruned_md, raw_md = article_md.strip(), pruned_md.strip(), raw_md.strip()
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


def truncate(text: str, max_chars: int | None) -> tuple[str, bool]:
    if not max_chars or len(text) <= max_chars:
        return text, False
    cut = text.rfind("\n", 0, max_chars)
    cut = cut if cut > max_chars * 0.8 else max_chars
    return text[:cut].rstrip() + f"\n\n[... cut at {max_chars} characters]", True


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
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._host_last: dict[str, float] = {}

    # ---- lifecycle ----

    async def __aenter__(self) -> "Reader":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        if self._reaper:
            self._reaper.cancel()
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
        if origin not in self._robots:
            parser: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
            try:
                import httpx

                async with httpx.AsyncClient(timeout=10, follow_redirects=True,
                                             headers={"User-Agent": self.settings.user_agent}) as c:
                    r = await c.get(origin + "/robots.txt")
                if r.status_code in (401, 403):
                    parser.disallow_all = True
                elif r.status_code >= 400:
                    parser.allow_all = True
                else:
                    parser.parse(r.text.splitlines())
            except Exception:
                parser = None  # robots.txt unreachable: treat as allowed
            self._robots[origin] = parser
        parser = self._robots[origin]
        return True if parser is None else parser.can_fetch(PRODUCT_TOKEN, url)

    async def _wait_turn(self, url: str) -> None:
        host = urlsplit(url).netloc
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            wait = self._host_last.get(host, 0) + self.settings.per_host_delay - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._host_last[host] = time.monotonic()

    # ---- reading ----

    @staticmethod
    def _to_page(res, mode: str, raw: bool, url: str | None = None,
                 html: str | None = None) -> Page:  # noqa: D401
        md = res.markdown
        page_url = url or res.url
        html = html if html is not None else (res.html or "")
        raw_md = getattr(md, "raw_markdown", None) or str(md or "")
        if raw:
            text = raw_md.strip()
        else:
            text = choose_content(extract_main(html, page_url),
                                  getattr(md, "fit_markdown", None) or "", raw_md,
                                  looks_like_article(html))
        title = ((res.metadata or {}).get("title") or "").strip()
        links = same_site_links(html, page_url)
        return Page(
            links=links,
            url=page_url, ok=bool(res.success), markdown=text, title=title, mode=mode,
            status=res.status_code, chars=len(text),
            error=None if res.success else _short_error(Exception(res.error_message or "fetch failed")),
        )

    async def _download(self, url: str, timeout: int):
        """GET with httpx: one retry on timeouts and dropped connections, size cap."""
        import httpx

        if self._client is None:
            self._client = httpx.AsyncClient(
                follow_redirects=True, max_redirects=8,
                headers={"User-Agent": self.settings.user_agent,
                         "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
                         "Accept-Language": "en-US,en;q=0.8"},
            )
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                async with self._client.stream("GET", url, timeout=timeout) as r:
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            raise ValueError(f"page is larger than {MAX_BYTES // 1_000_000} MB")
                    if r.status_code in (502, 503, 504) and attempt == 0:
                        await asyncio.sleep(3)
                        continue
                    return r, bytes(body)
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
                last_error = e
                if attempt == 0:
                    await asyncio.sleep(3)
        raise last_error or RuntimeError("fetch failed")

    async def _fetch_http(self, url: str, raw: bool, timeout: int) -> Page:
        try:
            r, body = await self._download(url, timeout)
        except Exception as e:
            msg = str(e) or type(e).__name__
            if "Timeout" in type(e).__name__:
                msg = "the site did not answer in time"
            return Page(url=url, ok=False, mode="http", error=msg[:300])
        final = str(r.url)
        ctype = r.headers.get("content-type", "").lower()
        if r.status_code >= 400:
            text = body[:20000].decode("utf-8", "replace")
            return Page(url=final, ok=False, mode="http", status=r.status_code,
                        markdown=text if "html" in ctype else "", error=f"HTTP {r.status_code}")
        if "pdf" in ctype or body[:5] == b"%PDF-":
            return _pdf_page(final, body, r.status_code)
        if ctype and not any(t in ctype for t in ("html", "xml", "text/plain")):
            return Page(url=final, ok=False, mode="http", status=r.status_code,
                        error=f"not a web page ({ctype.split(';')[0]})")
        html = body.decode(r.encoding or "utf-8", "replace")
        if "text/plain" in ctype:
            return Page(url=final, ok=True, mode="text", status=r.status_code,
                        markdown=html.strip(), chars=len(html.strip()))
        try:
            res = await (await self._get_http()).arun("raw:" + html, config=_run_config(timeout, browser=False))
        except Exception as e:
            return Page(url=final, ok=False, mode="http", error=_short_error(e))
        page = self._to_page(res, "http", raw, url=final, html=html)
        page.status = r.status_code
        if not page.ok and page.status == 200 and "minimal_text" not in (page.error or ""):
            page.ok, page.error = bool(page.markdown), page.error if not page.markdown else None
        return page

    async def _fetch_browser(self, url: str, raw: bool, timeout: int) -> Page:
        async with self._browser_slots:
            self._busy += 1
            try:
                crawler = await self._get_browser()
                res = await crawler.arun(url, config=_run_config(timeout, browser=True))
                return self._to_page(res, "browser", raw)
            except Exception as e:
                if "Executable doesn't exist" in str(e) or "playwright install" in str(e):
                    msg = "this page needs the headless browser; run `pagelamp setup` once"
                else:
                    msg = _short_error(e)
                return Page(url=url, ok=False, mode="browser", error=msg)
            finally:
                self._busy -= 1
                self._last_browser_use = time.monotonic()

    async def read(self, url: str, mode: str = "auto", raw: bool = False,
                   max_chars: int | None = None, timeout: int = 30) -> Page:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        # A long list is read a few pages at a time; the timeout counts from
        # when a page's turn comes, not from when it was queued.
        async with self._read_slots:
            return await self._read(url, mode, raw, max_chars, timeout)

    async def _read(self, url: str, mode: str, raw: bool,
                    max_chars: int | None, timeout: int) -> Page:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        url = _normalise(url)
        if not self.settings.allow_private_hosts and await is_private_host(url):
            return Page(url=url, ok=False, mode="blocked",
                        error="this address is on a private network; it is not allowed here")
        if self.settings.respect_robots and not await self.allowed_by_robots(url):
            return Page(url=url, ok=False, mode="robots",
                        error="robots.txt asks automated readers not to fetch this page")
        await self._wait_turn(url)

        if mode in ("auto", "http"):
            page = await self._fetch_http(url, raw, timeout)
            if page.status is None:
                page.status = error_status(page.error)
            # Only a page that loaded but came back nearly empty (a JavaScript app)
            # is worth a browser. Errors, refusals and rate limits are not.
            # Crawl4AI labels a near-empty page "blocked (minimal_text)"; with a 200
            # status that is just a page whose content is drawn by JavaScript.
            empty_shell = (not page.ok and page.status == 200
                           and "minimal_text" in (page.error or ""))
            thin = empty_shell or (page.ok and (
                page.chars < MIN_CHARS
                or (page.chars < 3000 and JS_SHELL_HINTS.search(page.markdown))))
            if mode == "auto" and thin and page.mode == "http" \
                    and not looks_like_challenge(page.markdown, page.status):
                page = await self._fetch_browser(url, raw, timeout)
        else:
            page = await self._fetch_browser(url, raw, timeout)

        if not self.settings.allow_private_hosts and page.url and page.url != url \
                and await is_private_host(page.url):
            return Page(url=url, ok=False, mode="blocked",
                        error="the page redirected to a private network address; not allowed here")
        if page.status == 429:
            return Page(url=url, ok=False, mode=page.mode, status=429,
                        error="the site says too many requests; wait before trying again")
        if looks_like_challenge(page.markdown, page.status):
            return Page(url=url, ok=False, mode=page.mode, status=page.status,
                        error="the site asked for a human check (CAPTCHA or bot challenge); "
                              "PageLamp does not get around these")
        page.markdown, page.truncated = truncate(page.markdown, max_chars)
        page.chars = len(page.markdown)
        return page

    async def read_many(self, urls: list[str], **kw) -> list[Page]:
        return list(await asyncio.gather(*(self.read(u, **kw) for u in urls)))
