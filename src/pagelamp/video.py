"""The page of a YouTube video: title, channel, date, length and the whole description.

The page carries these as data for its own scripts. The transcript is not read: YouTube's robots.txt
closes the addresses it comes from, and the site asks automated readers to prove they are human."""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from .sites import Found, _plain

NO_TRANSCRIPT = ("what is said in the video is not included: YouTube gives the transcript only to people. "
                 "On the video's page, open the description and press \"Show transcript\"")
_ID = r"([\w-]{11})"


def video_id(url: str) -> str | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.").removeprefix("m.").removeprefix("music.")
    if host == "youtu.be":
        found = re.match(rf"^/{_ID}/?$", parts.path)
    elif host in ("youtube.com", "youtube-nocookie.com"):
        if parts.path.rstrip("/") == "/watch":
            found = re.fullmatch(_ID, (parse_qs(parts.query).get("v") or [""])[0])
        else:
            found = re.match(rf"^/(?:shorts|live|embed|v)/(?!videoseries|live_stream){_ID}/?$", parts.path)
    else:
        return None
    return found.group(1) if found else None


def page_of_player(url: str) -> str | None:
    """The page of a video whose address is that of a player inside other pages, or of a Short, which the
    server answers with the cookie question more often."""
    number = video_id(url)
    return f"https://www.youtube.com/watch?v={number}" if number and re.match(r"^/(?:embed|v|shorts)/", urlsplit(url).path) else None


def _data(html: str, name: str) -> dict:
    """The value the page gives a variable in one of its scripts."""
    for m in re.finditer(name + r"(?:\"\])?\s*=\s*(?=\{)", html):
        try:
            value = json.JSONDecoder().raw_decode(html, m.end())[0]
        except ValueError:
            continue
        if value:
            return value
    return {}


def _first(data, name: str):
    """The first value with this name anywhere in the data. YouTube moves these around."""
    stack = [data]
    while stack:
        at = stack.pop()
        if isinstance(at, dict):
            if name in at:
                return at[name]
            stack.extend(reversed(at.values()))
        elif isinstance(at, list):
            stack.extend(reversed(at))
    return None


def _words(value) -> str:
    if isinstance(value, dict):
        return value.get("simpleText") or value.get("content") or "".join(r.get("text", "") for r in value.get("runs") or [])
    return ""


def _whole_links(value: dict) -> str:
    """The description of the page with its links in full: the page shows them cut, "example.com/a-lo..."."""
    raw = (value.get("content") or "").encode("utf-16-le")  # the places are counted the way JavaScript does
    out, at = [], 0
    for run in sorted(value.get("commandRuns") or [], key=lambda r: r.get("startIndex", 0)):
        start, end = 2 * run.get("startIndex", 0), 2 * (run.get("startIndex", 0) + run.get("length", 0))
        shown = raw[start:end].decode("utf-16-le", "replace")
        address = _target(run)
        full = address and _in_full(shown, address)
        if start < at or not full:
            continue
        out += [raw[at:start].decode("utf-16-le", "replace"), full]
        at = end
    return "".join(out) + raw[at:].decode("utf-16-le", "replace")


def _target(run: dict) -> str:
    """The address of a link in a description, without YouTube's own redirect."""
    address = (_first(run, "urlEndpoint") or _first(run, "webCommandMetadata") or {}).get("url") or ""
    if urlsplit(address).path == "/redirect":
        address = (parse_qs(urlsplit(address).query).get("q") or [""])[0]
    if address.startswith("/watch?"):
        address = "https://www.youtube.com/watch?v=" + (parse_qs(urlsplit(address).query).get("v") or [""])[0]
    return address if address.startswith("http") else ""


def _in_full(shown: str, address: str) -> str:
    """What a link says when the page shortened it: "example.com/a-lo...", "/ name" beside the sign of a
    network, "• title" beside the one of YouTube."""
    text = " ".join(shown.split())
    full = f"{text[2:]} ({address})" if text.startswith("• ") else address if text.endswith("...") or text.startswith("/ ") else ""
    return full and " " * shown[:1].isspace() + full + " " * shown[-1:].isspace()


def _runs(value: dict) -> str:
    return "".join((_target(r) and _in_full(r.get("text", ""), _target(r))) or r.get("text", "") for r in value.get("runs") or [])


def _length(seconds) -> str:
    total = int(seconds or 0)
    hours, minutes = divmod(total // 60, 60)
    return (f"{hours}:{minutes:02}" if hours else f"{minutes}") + f":{total % 60:02}" if total else ""


def _day(text: str) -> str:
    from .metadata import _dates

    found = _dates(text)
    return min(found[0][2]) if found and len(found[0][2]) == 1 else ""


def read_video(html: str, url: str) -> Found | None:
    """The video of this page, or None when the page does not have one."""
    number = video_id(url)
    if not number:
        return None
    player, page = _data(html, "ytInitialPlayerResponse"), _data(html, "ytInitialData")
    about = player.get("videoDetails") or {}
    if about.get("videoId", number) != number:
        about, player = {}, {}
    facts = (player.get("microformat") or {}).get("playerMicroformatRenderer") or {}
    main = _first(page, "videoPrimaryInfoRenderer") or {}
    panel = _first(page, "structuredDescriptionContentRenderer") or {}
    head, body = _first(panel, "videoDescriptionHeaderRenderer") or {}, _first(panel, "expandableVideoDescriptionBodyRenderer") or {}
    title = about.get("title") or _words(main.get("title")) or _words(_first(page, "shortsVideoTitleViewModel") and
                                                                     _first(page, "shortsVideoTitleViewModel").get("text"))
    if not title:
        return None
    owner, below = _first(page, "videoOwnerRenderer") or {}, _first(page, "videoSecondaryInfoRenderer") or {}
    place = facts.get("ownerProfileUrl") or _first(head.get("channelNavigationEndpoint"), "canonicalBaseUrl") \
        or _first(owner.get("navigationEndpoint"), "canonicalBaseUrl") or ""
    channel = (about.get("author") or _words(head.get("channel")) or _words(owner.get("title"))
               or (place.rsplit("/", 1)[-1] if "/@" in place else "")).strip()
    if place.startswith("/"):
        place = "https://www.youtube.com" + place
    place = place.replace("http://", "https://", 1) or (f"https://www.youtube.com/channel/{about['channelId']}" if about.get("channelId") else "")
    published = str(facts.get("publishDate") or facts.get("uploadDate") or "")[:10] or _day(_words(main.get("dateText")) or _words(head.get("publishDate")))
    text = about.get("shortDescription") or _whole_links(body.get("attributedDescriptionBodyText") or {}) or _runs(body.get("descriptionBodyText") or {}) \
        or _whole_links(below.get("attributedDescription") or {}) or _runs(below.get("description") or {})
    views = str(about.get("viewCount") or facts.get("viewCount") or re.sub(r"\D", "", _words(head.get("views"))))
    line = " · ".join(filter(None, [
        f"[{_plain(channel)}]({place})" if place and channel else _plain(channel) or place, f"published {published}" if published else "",
        f"length {_length(about.get('lengthSeconds'))}" if about.get("lengthSeconds") not in (None, "0") else "",
        f"{views} views" if views and views != "0" else ""]))
    out = [f"# {_plain(title)}", line, "## Description" if text else "", _plain(text)]
    return Found("\n\n".join(filter(None, out)), title, channel, published, description=text[:500], site_name="YouTube", note=NO_TRANSCRIPT)


def card_address(url: str) -> str:
    """Where YouTube gives programs the title and the channel of a video."""
    return "https://www.youtube.com/oembed?" + urlencode({"format": "json", "url": f"https://www.youtube.com/watch?v={video_id(url)}"})


def from_card(card: dict, why: str) -> Found:
    title, channel = str(card["title"]), str(card.get("author_name") or "")
    name = f"[{_plain(channel)}]({card['author_url']})" if card.get("author_url") else _plain(channel)
    return Found(f"# {_plain(title)}\n\n{name}", title, channel, site_name="YouTube",
                 note=f"only the title and the channel: {why}")
