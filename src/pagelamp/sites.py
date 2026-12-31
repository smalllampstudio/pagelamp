"""Sites whose pages are hard to read, but which publish the same content for programs.

Stack Overflow asks automated readers to stay off its pages and has a public API for them. A Google
document is an editor full of buttons, and Google exports the document itself. For such addresses the
content comes from the place the site made for it. robots.txt is followed there as well, and when that
place has nothing, the page is read like any other.

A function here gets the address, `get`, which fetches one address, and whether pictures are wanted, and
returns a Found."""
from __future__ import annotations

import asyncio
import datetime
import gzip
import io
import json
import re
import tarfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlencode, urlsplit

MOST_REPLIES = 50
MOST_ASKED = 5  # times a long thread is continued


class NotFound(Exception):
    """The site answered that this content is not there, or is not public. The message says which."""


class TryPage(Exception):
    """Nothing usable came from here; read the page itself."""


@dataclass
class Got:
    """An answer of the site: `get` never raises for an HTTP error."""
    status: int
    body: bytes
    url: str
    headers: object = None

    def json(self):
        try:
            return json.loads(self.body)
        except ValueError:
            raise TryPage from None


@dataclass
class Found:
    markdown: str = ""
    title: str = ""
    author: str = ""
    published: str = ""
    updated: str = ""
    description: str = ""
    site_name: str = ""
    note: str = ""
    file: bytes | None = None  # a file to convert, in place of Markdown
    kind: str = ""


Get = Callable[[str], Awaitable[Got]]


def _day(seconds: int | None) -> str:
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%d") if seconds else ""


_ADDRESS = re.compile(r"(https?://[^\s<>\[\]]+)")


def _escaped(text: str) -> str:
    """The signs of Markdown lose their meaning, except in the addresses of links."""
    return "".join(part if n % 2 else re.sub(r"([\\`*_\[\]<])", r"\\\1", part) for n, part in enumerate(_ADDRESS.split(text)))


def _lines(text: str) -> str:
    """Line breaks stay, and a line cannot turn into a heading or a list."""
    text = re.sub(r"(?m)^(\s*)([#>+-]|={3,})(?=\s|$)", r"\1\\\2", text.replace("\r\n", "\n"))
    text = re.sub(r"(?m)^(\s*\d+)([.)])(?=\s)", r"\1\\\2", text)
    return re.sub(r"(?<!\n)\n(?!\n)", "  \n", text.strip())


def _plain(text: str) -> str:
    """Text a person typed, as Markdown."""
    return _lines(_escaped(text))


def _from_html(html: str, base: str, images: bool = False) -> str:
    """The HTML of a post as Markdown, with its headings below ours."""
    import lxml.html

    from .core import content_markdown, tidy_markdown
    from .images import mark_images, put_images

    if not (html or "").strip():
        return ""
    html, pictures = mark_images(html, base) if images else (html, [])
    root = lxml.html.fragment_fromstring(html, create_parent="div")
    for el in list(root.iter("h1", "h2", "h3", "h4", "h5", "h6")):
        el.tag = f"h{min(6, int(el.tag[1]) + 2)}"
    return put_images(tidy_markdown(content_markdown(root, base)), pictures)


def _picture(what: str, words: str, address: str, images: bool) -> str:
    """A picture beside a post: its description, and with --images the picture itself."""
    if images and address.startswith("https://"):
        return f"![{_plain(' '.join(words.split()))}]({quote(address, safe=':/?&=%@,;+~!$-._')})"
    return f"{what}: {_plain(words or 'no description')}"


# ---- Stack Overflow and the other Stack Exchange sites ----

_STACK = re.compile(r"^(?:www\.)?((?:[a-z]{2}\.)?stackoverflow\.com|serverfault\.com|superuser\.com|askubuntu\.com|stackapps\.com"
                    r"|mathoverflow\.net|(?:[a-z0-9-]+\.)+stackexchange\.com)$")
# Names the fields we use: the texts, scores and authors of a question, its answers and the comments
_STACK_FIELDS = "!tmlrJq5LhTV1uF1VlSEYRhQxEAV5S8D"


async def _stack(url: str, get: Get, images: bool) -> Found | None:
    parts = urlsplit(url)
    host = _STACK.match(parts.hostname or "")
    path = re.match(r"^/(questions|q|a|answers)/(\d+)(?:/|$)", parts.path)
    if not host or not path or path[1] == "answers":
        return None
    site, number = host[1], path[2]

    async def ask(what: str, **more) -> list:
        got = await get(f"https://api.stackexchange.com/2.3/{what}?" + urlencode({"site": site, **more}))
        said = got.json()
        if got.status != 200:
            if said.get("error_name") == "throttle_violation":
                wait = re.search(r"available in (\d+) seconds", str(said.get("error_message")))
                minutes = -(-int(wait[1]) // 60) if wait else 0
                when = f"in {minutes} minutes" if 0 < minutes < 100 else f"in about {round(minutes / 60)} hours" if minutes else "within 24 hours"
                raise NotFound(f"Stack Exchange's API has answered as many questions from your address as it allows; it opens again {when}")
            raise TryPage
        return said.get("items") or []

    asked_for = int(number) if path[1] == "a" else 0
    if not asked_for and (last := re.search(r"/(\d+)/?$", parts.path[path.end():])) or (last := re.fullmatch(r"(\d+)", parts.fragment)):
        asked_for = int(last[1])  # /questions/1/title/2#2
    if path[1] == "a":
        answer = await ask(f"answers/{number}")
        if not answer:
            raise NotFound("there is no such answer, or it was deleted")
        number = str(answer[0]["question_id"])
    questions = await ask(f"questions/{number}", filter=_STACK_FIELDS)
    if not questions:
        raise NotFound("there is no such question, or it was deleted")
    q = questions[0]

    def who(post: dict) -> str:
        return _html_text((post.get("owner") or {}).get("display_name") or "a deleted user")

    def points(n: int) -> str:
        return f"{n} point" + ("" if n in (1, -1) else "s")

    def comments(post: dict) -> list[str]:
        said = [f"- {_from_html(c.get('body', ''), url).strip()} ({who(c)}, {points(c.get('score', 0))})" for c in post.get("comments") or []]
        return ["**Comments**", "\n".join(re.sub(r"\n+", " ", line) for line in said)] if said else []

    title = _html_text(q.get("title", ""))
    answers = sorted(q.get("answers") or [], key=lambda a: (not a.get("is_accepted"), -a.get("score", 0)))
    tags = ", ".join(q.get("tags") or [])
    out = [f"# {_plain(title)}",
           " · ".join(filter(None, [f"Asked by {who(q)} on {_day(q.get('creation_date'))}", points(q.get("score", 0)),
                                    f"tags: {tags}" if tags else ""]))]
    if q.get("closed_reason"):
        out.append(f"Closed: {_html_text(q['closed_reason'])}")
    out += [_from_html(q.get("body", ""), url, images), *comments(q)]
    for n, a in enumerate(answers, 1):
        out += [f"## Answer {n}" + (" (accepted)" if a.get("is_accepted") else "")
                + (" (the one the link points to)" if a.get("answer_id") == asked_for else ""),
                f"{who(a)} on {_day(a.get('creation_date'))} · {points(a.get('score', 0))}",
                _from_html(a.get("body", ""), url, images), *comments(a)]
    count = q.get("answer_count", len(answers))
    note = f"{len(answers)} of {count} answers came with the question" if count > len(answers) else ""
    if not count:
        out.append("No answers yet.")
    return Found("\n\n".join(filter(None, out)), title, who(q), _day(q.get("creation_date")), _day(q.get("last_edit_date")),
                 site_name="Stack Overflow" if f".{site}".endswith(".stackoverflow.com") else site, note=note)


def _html_text(text: str) -> str:
    from html import unescape

    return " ".join(unescape(text or "").split())


# ---- npm ----

_CUT = 64_000  # npm keeps only the first 65,536 characters of a README
_MOST_UNPACKED = 30_000_000
_MOST_README = 1_000_000


class _Bounded(io.RawIOBase):
    """The unpacked package, up to a limit: a small file can unpack to any size."""

    def __init__(self, packed: bytes):
        self.file, self.left = gzip.GzipFile(fileobj=io.BytesIO(packed)), _MOST_UNPACKED

    def read(self, size: int = -1) -> bytes:
        piece = self.file.read(min(size if size >= 0 else self.left, self.left))
        self.left -= len(piece)
        return piece


def _readme_in(packed: bytes) -> str:
    """The README of a package, which npm shows on its page."""
    try:
        with tarfile.open(fileobj=_Bounded(packed), mode="r|") as files:
            for file in files:
                if file.isfile() and file.size <= _MOST_README and re.match(r"(?i)^(?:\./)?[^/]+/readme(?:\.(?:md|markdown|txt))?$", file.name):
                    return files.extractfile(file).read().decode("utf-8", "replace").strip()
    except Exception:  # broken or made to break its reader
        pass
    return ""


async def _npm(url: str, get: Get, images: bool) -> Found | None:
    parts = urlsplit(url)
    path = re.match(r"^/package/((?:@[^/]+/)?[^/]+)(?:/v/([^/]+))?/?$", unquote(parts.path))
    if (parts.hostname or "").removeprefix("www.") != "npmjs.com" or not path:
        return None
    name, asked_for = path[1], path[2]
    home = "https://registry.npmjs.org/"
    try:
        got = await get(home + quote(name, safe="@"))
        whole = got.json()
        tags = whole.get("dist-tags") or {}
    except TryPage:  # hundreds of versions make this answer too large
        got, whole = await get(f"{home}-/package/{quote(name, safe='@')}/dist-tags"), {}
        tags = got.json()
    if got.status == 404:
        raise NotFound(f"npm has no package named {name}")
    if got.status != 200:
        raise TryPage
    if "unpublished" in (whole.get("time") or {}):
        raise NotFound(f"{name} was removed from npm by its author")
    latest = tags.get("latest") or ""
    version = tags.get(asked_for, asked_for) or latest
    if whole:
        this = (whole.get("versions") or {}).get(version)
    else:
        one = await get(f"{home}{quote(name, safe='@')}/{quote(version, safe='')}")
        this = one.json() if one.status == 200 else None
        if one.status not in (200, 404):
            raise TryPage
    if this is None:
        raise NotFound(f"npm has no version {version} of {name}")

    def link(value, short: bool = False) -> str:
        value = value.get("url") if isinstance(value, dict) else value
        value = re.sub(r"^git\+|\.git$", "", str(value or ""))
        value = re.sub(r"^(?:git|ssh)://(?:git@)?|^http://(?=github\.com/)", "https://", value)
        value = re.sub(r"^(?:git@github\.com:|github:)", "https://github.com/", value)
        return f"https://github.com/{value}" if short and re.fullmatch(r"[\w.-]+/[\w.-]+", value) else value

    repository = this.get("repository") or whole.get("repository")
    known = str(whole.get("readme") or "").strip()
    known = "" if known.startswith("ERROR: No README") else known
    readme, note = known if version == latest and len(known) < _CUT else "", ""
    dist = this.get("dist") or {}
    packed = str(dist.get("tarball") or "")
    if not readme and packed.startswith(home) and (dist.get("unpackedSize") or 0) <= _MOST_UNPACKED:
        try:
            file = await get(packed)
            readme = await asyncio.to_thread(_readme_in, file.body) if file.status == 200 else ""
        except TryPage:
            pass
    if not readme and known:
        readme = known
        note = "the README is the one of the latest version" if version != latest else "npm's registry keeps only the beginning of this README"
    if not readme and (at := re.match(r"https://github\.com/([\w.-]+/[\w.-]+)/?$", link(repository, True))):
        folder = str(repository.get("directory") or "").strip("/") if isinstance(repository, dict) else ""

        async def raw(file_name: str) -> str:
            file = await get(f"https://raw.githubusercontent.com/{at[1]}/HEAD/" + quote(f"{folder}/{file_name}".lstrip("/")))
            return file.body[:_MOST_README].decode("utf-8", "replace").strip() if file.status == 200 else ""

        try:
            readme = await raw("README.md") or await raw("readme.md")
            if re.fullmatch(r"[\w./-]+\.md", readme):  # a link to the file with the text
                readme = await raw(readme.removeprefix("./"))
        except TryPage:
            readme = ""
        note = "the README comes from the repository; it may be newer than this version" if readme else ""
    if not readme:
        note = "npm's registry sends no README for this version; the repository may have one"

    licence = this.get("license") or whole.get("license") or ""
    needs = this.get("dependencies") or {}
    released = str((whole.get("time") or {}).get(version) or "")[:10]
    facts = [("Version", f"{version}" + (f" (released {released})" if released else "") + (f", latest is {latest}" if version != latest and latest else "")),
             ("License", licence.get("type", "") if isinstance(licence, dict) else str(licence)),
             ("Repository", link(repository, True)),
             ("Homepage", link(this.get("homepage") or whole.get("homepage"))),
             ("Install", f"`npm install {name}" + (f"@{asked_for}" if asked_for else "") + "`"),
             ("Deprecated", str(this.get("deprecated") or "")),
             ("Dependencies", ", ".join(f"{k} {v}" for k, v in needs.items()) if needs else "none")]
    about = str(this.get("description") or whole.get("description") or "")
    out = [f"# {name}", _plain(about), "\n".join(f"- {k}: {v}" for k, v in facts if v), readme]
    author = whole.get("author") or this.get("author")
    return Found("\n\n".join(filter(None, out)), name, author.get("name", "") if isinstance(author, dict) else "",
                 updated=released, description=about, site_name="npm", note=note)


# ---- Google Docs, Sheets and Slides ----

_GOOGLE = {"document": ("md", "markdown"), "spreadsheets": ("xlsx", "xlsx"), "presentation": ("pptx", "pptx")}


async def _google(url: str, get: Get, images: bool) -> Found | None:
    parts = urlsplit(url)
    path = re.match(r"^/(document|spreadsheets|presentation)/(?:u/\d+/)?d/(?!e/)([\w-]{20,})(?:/(?:edit|view|preview|mobilebasic|htmlview|copy)?)?$", parts.path)
    if parts.hostname != "docs.google.com" or not path:
        return None
    what, number = path[1], path[2]
    form, kind = _GOOGLE[what]
    base = f"https://docs.google.com/{what}/d/{number}/export"
    got = await get(f"{base}/pptx" if what == "presentation" else f"{base}?format={form}")
    if got.status in (401, 403) or (urlsplit(got.url).hostname or "").startswith("accounts."):
        raise NotFound("this Google file is not shared with everyone who has the link, or its owner turned off downloads")
    if got.status == 404:
        raise NotFound("Google has no file at this address")
    if got.status != 200 or got.body[:200].lstrip()[:1] == b"<":
        raise TryPage
    name = re.search(r"filename\*=UTF-8''([^;]+)", (got.headers or {}).get("content-disposition", ""))
    title = re.sub(r"\.(?:md|xlsx|pptx)$", "", unquote(name[1])) if name else ""
    body = got.body
    if kind == "markdown":  # the pictures come along as letters, a hundred times the text
        body = re.sub(rb"(?m)^\[([^\]\n]+)\]:\s*<?data:[^\n]*\n?", b"", body)
        body = re.sub(rb"!\[([^\]\n]*)\]\[[^\]\n]*\]", lambda m: b"(picture: " + m[1] + b")" if m[1] else b"(picture)", body)
    return Found(file=body, kind=kind, title=title,
                 site_name={"document": "Google Docs", "spreadsheets": "Google Sheets", "presentation": "Google Slides"}[what])


# ---- Bluesky ----

async def _bluesky(url: str, get: Get, images: bool) -> Found | None:
    parts = urlsplit(url)
    path = re.match(r"^/profile/([^/]+)/post/([a-z0-9]+)/?$", unquote(parts.path))
    if parts.hostname != "bsky.app" or not path:
        return None

    async def ask(uri: str, above: int) -> dict:
        got = await get("https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread?"
                        + urlencode({"uri": uri, "depth": 10, "parentHeight": above}))
        said = got.json()
        found = said.get("thread") or {}
        if "post" in found:
            return found
        if said.get("error") == "NotFound" or found.get("notFound"):
            raise NotFound("Bluesky has no such post, or it was deleted")
        if found.get("blocked"):
            raise NotFound("Bluesky does not show this post to everyone")
        raise TryPage

    thread = await ask(f"at://{path[1]}/app.bsky.feed.post/{path[2]}", 80)

    def hides(post: dict) -> bool:
        """The author asks apps to show their posts only to people who are signed in."""
        return any(label.get("val") == "!no-unauthenticated" for label in (post.get("author") or {}).get("labels") or [])

    def who(post: dict) -> str:
        a = post.get("author") or {}
        return f"{_plain(a.get('displayName') or '')} (@{a.get('handle', '')})".strip()

    def words(record: dict) -> str:
        """The text of a post; its links are byte ranges beside the text."""
        raw, out, at = (record.get("text") or "").encode(), [], 0
        for f in sorted(record.get("facets") or [], key=lambda f: f.get("index", {}).get("byteStart", 0)):
            uri = next((x["uri"] for x in f.get("features") or [] if x.get("uri")), None)
            start, end = f.get("index", {}).get("byteStart", 0), f.get("index", {}).get("byteEnd", 0)
            if not uri or start < at or end > len(raw):
                continue
            out += [_marked(raw[at:start]), f"[{_marked(raw[start:end])}]({uri})"]
            at = end
        return _lines("".join(out) + _marked(raw[at:]))

    def added(embed: dict | None) -> list[str]:
        """The pictures, link card or quoted post below the text."""
        embed, out = embed or {}, []
        if "media" in embed:
            out += added(embed["media"])
        for picture in embed.get("images") or []:
            out.append(_picture("Picture", picture.get("alt") or "", picture.get("fullsize") or "", images))
        if "playlist" in embed:
            out.append(f"Video: {_plain(embed.get('alt') or 'no description')}")
        card = embed.get("external")
        if card:
            out.append(f"Link: [{_plain(card.get('title') or card.get('uri', ''))}]({card.get('uri', '')})"
                       + (f"  \n{_plain(card['description'])}" if card.get("description") else ""))
        quoted = embed.get("record") or {}
        quoted = quoted if "value" in quoted else quoted.get("record") or {}
        if isinstance(quoted, dict) and isinstance(quoted.get("value"), dict) and not hides(quoted):
            text = words(quoted["value"])
            out.append("\n".join("> " + line for line in f"Quoting {who(quoted)}:\n\n{text}".splitlines()))
        return out

    def show(post: dict) -> list[str]:
        record = post.get("record") or {}
        counts = " · ".join(f"{post[k]} {name}" for k, name in (("likeCount", "likes"), ("repostCount", "reposts"), ("replyCount", "replies")) if post.get(k))
        return [" · ".join(filter(None, [f"**{who(post)}**", str(record.get("createdAt") or "")[:10], counts])),
                words(record), *added(post.get("embed"))]

    post = thread["post"]
    if hides(post):
        raise NotFound("the author shows their posts only to people who are signed in to Bluesky")
    above, up = [], thread.get("parent")
    while up and up.get("post"):
        above.append(up["post"])
        up = up.get("parent")
    record = post.get("record") or {}
    name = (post.get("author") or {}).get("displayName") or (post.get("author") or {}).get("handle") or ""
    title = f"{name} on Bluesky"
    out = [f"# {_plain(title)}"]
    if above:
        out.append("## Earlier in the thread")
        for earlier in reversed(above):
            out += ["(shown only to people who are signed in)"] if hides(earlier) else show(earlier)
        out.append("## Post")
    out += show(post)
    writer, cut = (post.get("author") or {}).get("did"), False

    def by_writer(node: dict) -> list[dict]:
        return [r for r in node.get("replies") or [] if r.get("post") and (r["post"].get("author") or {}).get("did") == writer]

    def length(node: dict) -> int:
        if not node.get("replies") and node["post"].get("replyCount"):
            return 2  # the answer ended here; there may be more
        return 1 + max(map(length, by_writer(node)), default=0)

    def own(node: dict) -> list[dict]:
        """What the author answered to a post of their own: the answer that goes on longest at the end, the others in their order."""
        found = sorted(by_writer(node), key=lambda r: str((r["post"].get("record") or {}).get("createdAt") or ""))
        longest = max(found, key=length, default=None)
        return [r for r in found if r is not longest] + [longest] * (longest is not None)

    def branch(node: dict) -> list[str]:
        return show(node["post"]) + [text for r in own(node) for text in branch(r)]

    first = here = next(reversed(own(thread)), None)
    asked = 0
    while here is not None:
        out += show(here["post"])
        after = own(here)
        if not after and not here.get("replies") and here["post"].get("replyCount") and here["post"].get("uri"):
            if asked == MOST_ASKED:  # a thread of more than fifty posts
                cut = True
                break
            asked += 1
            try:
                after = own(await ask(here["post"]["uri"], 0))
            except (NotFound, TryPage):
                cut = True
                break
        for beside in after[:-1]:  # "a typo, sorry"
            out += branch(beside)
        here = after[-1] if after else None
    replies = [r["post"] for r in thread.get("replies") or [] if r.get("post") and r is not first and not hides(r["post"])]
    replies.sort(key=lambda p: ((p.get("author") or {}).get("did") != writer, -p.get("likeCount", 0)))
    if replies:
        out.append("## Replies")
    for reply in replies[:MOST_REPLIES]:
        out += show(reply)
    total = (post.get("replyCount") or 0) - (first is not None)
    shown = min(len(replies), MOST_REPLIES)
    notes = ["the thread may go on"] * cut + [f"{shown} of {total} replies are shown"] * (total > shown)
    return Found("\n\n".join(filter(None, out)), title, name, str(record.get("createdAt") or "")[:10],
                 description=(record.get("text") or "")[:500], site_name="Bluesky", note="; ".join(notes))


def _marked(raw: bytes) -> str:
    return _escaped(raw.decode("utf-8", "replace"))


# ---- Mastodon ----

async def _mastodon(url: str, get: Get, images: bool) -> Found | None:
    """A post on any Mastodon server: the address looks the same on all of them."""
    parts = urlsplit(url)
    path = re.match(r"^/@[\w.-]+(?:@[\w.-]+)?/(\d{1,20})/?$", unquote(parts.path))
    if not path or (len(path[1]) < 17 and parts.hostname != "mastodon.social"):
        return None
    base = f"https://{parts.netloc}/api/v1/statuses/{path[1]}"
    got = await get(base)
    post = got.json()
    if got.status != 200 or not isinstance(post, dict) or "content" not in post or "account" not in post:
        raise TryPage
    try:
        got = await get(base + "/context")
        around = got.json() if got.status == 200 else None
    except TryPage:
        around = None
    lost, around = not isinstance(around, dict), around if isinstance(around, dict) else {}

    def show(p: dict) -> list[str]:
        who = p["account"]
        counts = " · ".join(f"{p[k]} {name}" for k, name in (("favourites_count", "favourites"), ("reblogs_count", "boosts"), ("replies_count", "replies")) if p.get(k))
        out = [" · ".join(filter(None, [f"**{_plain(who.get('display_name') or who.get('username', ''))} (@{who.get('acct', '')})**",
                                        str(p.get("created_at") or "")[:10], counts])),
               f"Content warning: {_plain(p['spoiler_text'])}" if p.get("spoiler_text") else "", _from_html(p.get("content", ""), url, images)]
        for file in p.get("media_attachments") or []:
            kind = str(file.get("type") or "file")
            out.append(_picture(kind.capitalize(), file.get("description") or "", file.get("url") or "", images and kind == "image"))
        for option in (p.get("poll") or {}).get("options") or []:
            out.append(f"- {_plain(option.get('title', ''))} ({option.get('votes_count') or 0} votes)")
        card = p.get("card")
        if card and card.get("url"):
            out.append(f"Link: [{_plain(card.get('title') or card['url'])}]({card['url']})")
        return out

    name = post["account"].get("display_name") or post["account"].get("username") or ""
    title = f"{name} on Mastodon"
    above, replies = around.get("ancestors") or [], around.get("descendants") or []
    out = [f"# {_plain(title)}"]
    if above:
        out += ["## Earlier in the thread", *(line for p in above for line in show(p)), "## Post"]
    out += show(post)
    if replies:
        out += ["## Replies", *(line for p in replies[:MOST_REPLIES] for line in show(p))]
    total, shown = max(len(replies), post.get("replies_count") or 0), min(len(replies), MOST_REPLIES)
    note = "the server did not send the posts around this one" if lost else f"{shown} of {total} replies are shown" if total > shown else ""
    return Found("\n\n".join(filter(None, out)), title, name, str(post.get("created_at") or "")[:10], str(post.get("edited_at") or "")[:10],
                 description=_html_text(re.sub(r"<[^>]+>", " ", post["content"]))[:500], site_name="Mastodon", note=note)


SITES = (_stack, _npm, _google, _bluesky, _mastodon)

# Pages that load their content with scripts beside a long list of branches or files: the part to read
_PARTS = ((re.compile(r"^https://gitlab\.com/(?!explore|help|users|dashboard|groups|-/)[^/?#]+(?:/(?!-)[^/?#]+)+/?(?:[?#].*)?$"),
           "[data-testid=project-name-content], .home-panel-description, .blob-viewer .md, .blob-viewer pre"),
          (re.compile(r"^https://gitlab\.com/[^?#]+/-/blob/"), ".blob-viewer .md, .blob-viewer pre"))


def part_to_read(url: str) -> str | None:
    """The CSS selector of the content, on a page where only the browser finds it."""
    return next((css for pattern, css in _PARTS if pattern.match(url)), None)


async def read_site(url: str, get: Get, images: bool = False) -> Found | None:
    """The content of an address of one of these sites. None: not one of them, or read the page itself."""
    for site in SITES:
        try:
            found = await site(url, get, images)
        except TryPage:
            return None
        except (KeyError, TypeError, AttributeError, IndexError):
            return None  # the site changed its answers
        if found is not None:
            return found
    return None
