"""Read a whole docs site (or one section of it) and build llms.txt and llms-full.txt."""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit, urlunsplit

from .core import Page, Reader, _normalise

SKIP_EXT = (".pdf", ".zip", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".mp4",
            ".mp3", ".css", ".js", ".json", ".xml", ".ico", ".dmg", ".exe", ".gz", ".txt")
MAX_SITEMAP_URLS = 5000


def canonical(url: str) -> str:
    p = urlsplit(url)
    path = p.path or "/"
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, p.query, ""))


def _page_key(url: str) -> str:
    """The same for /guide, /guide/index.html and /guide.md, the Markdown twin docs sites link to."""
    p = urlsplit(canonical(url))
    path = re.sub(r"(?:/index)?\.md$|/index\.html?$", "", p.path) or "/"
    return urlunsplit((p.scheme, p.netloc, path, p.query, ""))


def scope_of(start_url: str) -> tuple[str, str]:
    """Host and path prefix: https://x.com/docs/intro -> ("x.com", "/docs/")."""
    p = urlsplit(start_url)
    path = p.path or "/"
    if not path.endswith("/"):
        path = path.rsplit("/", 1)[0] + "/"
    return p.netloc.lower(), path


def folder_of(start: str, scope: tuple[str, str], final: str, known) -> tuple[str, str]:
    """The scope, or the narrower one when the start address is itself a folder written without
    its last slash: the site sends the reader to .../guides/, or has pages under .../guides/."""
    parts = urlsplit(start)
    if not parts.path.strip("/") or parts.path.endswith("/") or "." in parts.path.rsplit("/", 1)[-1]:
        return scope
    folder = (scope[0], parts.path + "/")
    if urlsplit(final).path == folder[1] or sum(in_scope(u, folder) for u in {_page_key(u) for u in known} - {_page_key(start)}) >= 3:
        return folder
    return scope


def in_scope(url: str, scope: tuple[str, str]) -> bool:
    p = urlsplit(url)
    host, prefix = scope
    if p.netloc.lower() != host or p.scheme not in ("http", "https"):
        return False
    if p.path.lower().endswith(SKIP_EXT):
        return False
    path = posixpath.normpath(p.path or "/")
    path = path if path.endswith("/") else path + "/"
    return path.startswith(prefix) and ".." not in p.path.split("/")


def build_llms_txt(site_name: str, start_url: str, pages: list[Page]) -> str:
    lines = [f"# {site_name}", "", f"> Pages read from {start_url}", "", "## Pages", ""]
    for p in pages:
        title = (p.title or p.url).replace("[", "(").replace("]", ")")
        desc = f": {p.description}" if p.description else ""
        lines.append(f"- [{title}]({p.url}){desc}")
    return "\n".join(lines) + "\n"


def build_llms_full_txt(site_name: str, pages: list[Page]) -> str:
    parts = [f"# {site_name}\n"]
    for p in pages:
        cid = (p.hidden or {}).get("id")
        label = f"\nPageLamp copy id: {cid}" if cid else ""
        parts.append(f"\n---\n\nSource: {p.url}{label}\n\n# {p.title or p.url}\n\n{p.markdown}\n")
    return "".join(parts)


_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)


async def sitemap_urls(reader: Reader, start: str) -> list[str]:
    """Page URLs listed in the site's sitemap.xml (one level of sitemap index followed)."""
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(start))
    found: list[str] = []
    todo = [origin + "/sitemap.xml"]
    top = "/" + urlsplit(start).path.split("/")[1] + "/" if urlsplit(start).path.strip("/") else ""  # /docs/ of /docs or /docs/start/here
    if "." in top:
        top = ""
    seen = set(todo)
    fetched = 0
    while (todo or top) and fetched < 6 and len(found) < MAX_SITEMAP_URLS:
        if fetched and top:  # after the first one: the docs may have their own
            own, top = f"{origin}{top}", ""
            if not any(u.startswith(own) for u in found + todo):
                todo.insert(0, own + "sitemap.xml")
                seen.add(todo[0])
            if not todo:
                break
        url = todo.pop(0)
        fetched += 1
        if reader.settings.respect_robots and not await reader.allowed_by_robots(url):
            continue
        await reader._wait_turn(url)
        try:
            r, body = await reader._download(url, 15, max_bytes=10_000_000, retry=False)
        except Exception:
            continue
        if r.status_code >= 400:
            continue
        for m in _LOC.finditer(body.decode("utf-8", "replace")):
            loc = urljoin(url, m.group(1).replace("&amp;", "&"))
            if "{0.scheme}://{0.netloc}".format(urlsplit(loc)).lower() != origin.lower():
                continue  # sitemaps and pages on other sites are not followed
            if loc.lower().endswith(".xml") or "sitemap" in urlsplit(loc).path.lower():
                if loc not in seen and len(seen) < 6:
                    seen.add(loc)
                    todo.append(loc)
            else:
                found.append(loc)
                if len(found) >= MAX_SITEMAP_URLS:
                    break
    return found[:MAX_SITEMAP_URLS]


@dataclass
class SiteResult:
    start: str
    name: str
    pages: list[Page] = field(default_factory=list)
    failed: list[Page] = field(default_factory=list)
    left: int = 0  # pages found but not read, because max_pages was reached

    @property
    def llms_txt(self) -> str:
        return build_llms_txt(self.name, self.start, self.pages)

    @property
    def llms_full_txt(self) -> str:
        return build_llms_full_txt(self.name, self.pages)


async def read_site(reader: Reader, start: str, max_pages: int = 50, *, batch: int = 3,
                    use_sitemap: bool = True, on_page=None, **read_kw) -> SiteResult:
    """Read pages under the start URL's folder, breadth first, up to max_pages.

    Pages listed in sitemap.xml under the same folder are read first, then links
    found on the pages. on_page(page) is called for every page read; return False
    from it to stop early.
    """
    if max_pages < 1:
        raise ValueError("max_pages must be 1 or more")
    raw_start = _normalise(start)
    scope = scope_of(raw_start)  # before canonical(), which drops the folder's trailing slash
    start = canonical(raw_start)
    queue = [start]
    seen = {_page_key(start)}
    if use_sitemap:
        for u in await sitemap_urls(reader, start):
            c = canonical(u)
            if _page_key(c) not in seen and in_scope(c, scope):
                seen.add(_page_key(c))
                queue.append(c)
    result = SiteResult(start=start, name="")
    stop, queue_is_new = False, True
    while queue and len(result.pages) < max_pages and not stop:
        take = min(batch, max_pages - len(result.pages))
        group, queue = queue[:take], queue[take:]
        if queue_is_new:  # the first page says whether the address is a folder
            queue, group = group[1:] + queue, group[:1]
        for page in await reader.read_many(group, **read_kw):
            if queue_is_new:
                queue_is_new = False
                scope = folder_of(raw_start, scope, page.url, [*queue, *map(canonical, page.links)])
                queue = [u for u in queue if in_scope(u, scope)]
            for link in page.links:
                c = canonical(link)
                if _page_key(c) not in seen and in_scope(c, scope):
                    seen.add(_page_key(c))
                    queue.append(c)
            (result.pages if page.ok else result.failed).append(page)
            if on_page is not None and on_page(page) is False:
                stop = True
            if stop or len(result.pages) >= max_pages:
                break
    result.left = len(queue)
    first = result.pages[0] if result.pages else None
    result.name = (first.site_name or first.title if first else "") or scope[0]
    return result
