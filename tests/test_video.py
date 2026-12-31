"""Videos on YouTube, and pages that ask something before they show themselves."""
import asyncio
import json

import httpx
import pytest

from pagelamp import core
from pagelamp.core import HUMAN_CHECK, Reader, Settings
from pagelamp.video import NO_TRANSCRIPT, read_video, video_id

ID = "abcdefghijk"
SHORT = f"https://www.youtube.com/shorts/{ID}"


def page_of(player=None, data=None):
    return f"<html><head><title>YouTube</title></head><body><script>var ytInitialPlayerResponse = null;var ytInitialPlayerResponse = {json.dumps(player or {'a': 1})};var x;</script>" \
           f"<script>var ytInitialData = {json.dumps(data or {'b': 1})};</script></body></html>"


PLAYER = {"videoDetails": {"videoId": ID, "title": "A lamp & more", "author": "Ann", "channelId": "UC1", "lengthSeconds": "3723", "viewCount": "12",
                           "shortDescription": "First line\n0:00 Start\n# not a heading\nhttps://example.com/a_b"},
          "microformat": {"playerMicroformatRenderer": {"publishDate": "2026-12-28T12:09:51-08:00", "ownerProfileUrl": "http://www.youtube.com/@ann"}}}


def link(shown, url):
    start = len(ABOUT[:ABOUT.index(shown)].encode("utf-16-le")) // 2
    return {"startIndex": start, "length": len(shown), "onTap": {"innertubeCommand": {"commandMetadata": {"webCommandMetadata": {"url": url}}, **({"urlEndpoint": {"url": url}} if url.startswith("http") else {})}}}


ABOUT = "🕯 See https://example.com/lo... and  / ann  or  • Other vid..."
PANEL = {"engagementPanels": [{"structuredDescriptionContentRenderer": {"items": [
    {"videoDescriptionHeaderRenderer": {"channel": {"simpleText": "Ann "}, "views": {"simpleText": "3,249 views"}, "publishDate": {"simpleText": "Dec 28, 2026"},
                                        "channelNavigationEndpoint": {"browseEndpoint": {"canonicalBaseUrl": "/@ann"}}}},
    {"expandableVideoDescriptionBodyRenderer": {"attributedDescriptionBodyText": {"content": ABOUT, "commandRuns": [
        link("https://example.com/lo...", "https://www.youtube.com/redirect?event=x&q=https%3A%2F%2Fexample.com%2Flong%2Faddress"),
        link("  / ann ", "https://www.youtube.com/redirect?q=https%3A%2F%2Fx.example%2Fann"),
        link("  • Other vid...", "/watch?v=11111111111&t=3")]}}}]}}]}


@pytest.mark.parametrize("url", [SHORT, f"https://youtu.be/{ID}?t=3", f"https://m.youtube.com/watch?app=x&v={ID}", f"https://www.youtube.com/live/{ID}", f"https://www.youtube.com/embed/{ID}"])
def test_the_addresses_of_a_video(url):
    assert video_id(url) == ID


@pytest.mark.parametrize("url", ["https://www.youtube.com/@ann", "https://www.youtube.com/watch?v=short", "https://www.youtube.com/playlist?list=x", f"https://example.com/watch?v={ID}"])
def test_other_addresses(url):
    assert video_id(url) is None


def test_the_video_from_the_data_of_the_player():
    found = read_video(page_of(PLAYER), SHORT)
    assert found.markdown.startswith("# A lamp & more\n\n[Ann](https://www.youtube.com/@ann) · published 2026-12-28 · length 1:02:03 · 12 views\n\n## Description\n\nFirst line  \n0:00 Start  \n\\# not a heading")
    assert (found.author, found.published, found.note) == ("Ann", "2026-12-28", NO_TRANSCRIPT)


def test_the_video_from_the_description_beside_a_player_that_is_locked():
    data = {**PANEL, "overlay": {"shortsVideoTitleViewModel": {"text": {"content": "A lamp"}}}}
    found = read_video(page_of({"playabilityStatus": {"status": "LOGIN_REQUIRED"}}, data), SHORT)
    assert "[Ann](https://www.youtube.com/@ann) · published 2026-12-28 · 3249 views" in found.markdown
    assert "🕯 See https://example.com/long/address and" in found.markdown and "https://x.example/ann" in found.markdown
    assert "Other vid... (https://www.youtube.com/watch?v=11111111111)" in found.markdown


def test_a_page_without_the_video():
    assert read_video("<html><title>YouTube</title></html>", SHORT) is None
    assert read_video(page_of({**PLAYER, "videoDetails": {**PLAYER["videoDetails"], "videoId": "other_video"}}), SHORT) is None


def reading(monkeypatch, answers, url=SHORT, mode="auto", browser=None):
    async def download(self, address, timeout, *a, **k):
        for part, (status, final, body) in answers.items():
            if part in address:
                return httpx.Response(status, request=httpx.Request("GET", final or address), headers={"content-type": "text/html"}), body.encode()
        raise AssertionError(address)

    async def allowed(self, url):
        return True

    async def fetch(self, address, want, timeout):
        assert browser is not None, "the browser is not needed"
        return browser

    monkeypatch.setattr(Reader, "_download", download)
    monkeypatch.setattr(Reader, "allowed_by_robots", allowed)
    monkeypatch.setattr(Reader, "_fetch_browser", fetch)

    async def go():
        async with Reader(Settings(allow_private_hosts=True, per_host_delay=0)) as reader:
            return await reader.read(url, mode)

    return asyncio.run(go())


CARD = json.dumps({"title": "A lamp", "author_name": "Ann", "author_url": "https://www.youtube.com/@ann"})
CONSENT = "https://consent.youtube.com/m?continue=x"


def test_a_video_needs_no_browser(monkeypatch):
    page = reading(monkeypatch, {"/watch?v=": (200, None, page_of(PLAYER))})
    assert page.ok and page.mode == "http" and page.title == "A lamp & more" and "transcript" in page.note


def test_a_player_inside_another_page_is_the_page_of_its_video(monkeypatch):
    page = reading(monkeypatch, {"/watch?v=" + ID: (200, None, page_of(PLAYER))}, f"https://www.youtube.com/embed/{ID}?rel=0")
    assert page.ok and page.title == "A lamp & more" and page.url == f"https://www.youtube.com/embed/{ID}?rel=0"


def test_youtube_changed_its_data(monkeypatch):
    def broken(*_):
        raise RecursionError

    monkeypatch.setattr(core, "read_video", broken)
    page = reading(monkeypatch, {"/watch?v=": (200, None, page_of(PLAYER)), "/oembed": (200, None, CARD)}, mode="http")
    assert page.ok and page.title == "A lamp"


def test_the_cookie_question_is_never_the_answer(monkeypatch):
    ask = "<html><body><h1>Before you continue</h1>" + "<p>We use cookies and data to keep the service running for everyone.</p>" * 20 + "</body></html>"
    page = reading(monkeypatch, {"example.com": (200, "https://consent.example.com/m", ask)}, "https://www.example.com/a", "http")
    assert not page.ok and "asks about cookies" in page.error
    there = core.Page(url="https://www.example.com/a", ok=True, markdown="Story " * 100, mode="browser", status=200)
    assert reading(monkeypatch, {"example.com": (200, "https://consent.example.com/m", ask)}, "https://www.example.com/a", browser=there).markdown == there.markdown
    # Asked for by name, it is a page like any other
    assert "We use cookies" in reading(monkeypatch, {"consent": (200, None, ask)}, "https://consent.example.com/m", "http").markdown


def test_only_the_title_when_youtube_does_not_let_us_in(monkeypatch):
    sorry = "<html><body>Our systems have detected unusual traffic from your computer network.</body></html>"
    page = reading(monkeypatch, {"/oembed": (200, None, CARD), "/watch?v=": (429, None, sorry)})
    assert page.ok and page.markdown == "# A lamp\n\n[Ann](https://www.youtube.com/@ann)" and "human check" in page.note
    gone = reading(monkeypatch, {"/oembed": (404, None, "Not Found"), "/watch?v=": (200, None, "<html></html>")}, mode="http")
    assert not gone.ok and "no public video" in gone.error
    locked = reading(monkeypatch, {"/oembed": (401, None, "Unauthorized"), "/watch?v=": (200, None, "<html></html>")}, mode="http")
    assert "no public video" not in (locked.error or "")


def test_the_button_amazon_asks_to_press(monkeypatch):
    form = '<html><title>Amazon.de</title><body><h4>Klicke auf die Schaltfläche unten, um den Einkauf fortzusetzen</h4><form method="get" action="/errors_page/validateCaptcha" name=""></form></body></html>'
    page = reading(monkeypatch, {"amazon": (200, None, form)}, "https://www.amazon.de/dp/B0BDHWDR12")
    assert not page.ok and page.error == HUMAN_CHECK
    wait = "<html><head><title>Just a moment...</title></head><body>" + "<script>x</script>" * 400 + "</body></html>"
    page = reading(monkeypatch, {"example.com": (403, None, wait)}, "https://example.com/a", "http")
    assert page.error == HUMAN_CHECK and not page.markdown


def test_what_only_speaks_of_such_a_question_is_no_question(monkeypatch):
    form = '<form action="/errors/validateCaptcha">'
    article = f"<html><body><h1>Amazon</h1><p>The page has this form in it.</p>{form}</form></body></html>"
    page = reading(monkeypatch, {"example.com": (200, None, article)}, "https://example.com/a", "http")
    assert page.ok and "this form" in page.markdown
    sold = "<html><body><h1>Oak lamp</h1><p>This lamp is sold out. It is 40 cm high and made of oak.</p><p>Click the button below to continue shopping.</p></body></html>"
    page = reading(monkeypatch, {"example.com": (200, None, sold)}, "https://example.com/lamp", "http")
    assert page.ok and "40 cm" in page.markdown
    gone = "<html><head><title>hCaptcha</title></head><body>" + "<p>This page does not exist.</p>" * 200 + "</body></html>"
    page = reading(monkeypatch, {"example.com": (404, None, gone)}, "https://example.com/gone", "http")
    assert page.error == "HTTP 404"


def test_a_challenge_with_a_good_status(monkeypatch):
    page = reading(monkeypatch, {"example.com": (202, None, "<html><script>window.awsWafCookieDomainList = [];</script></html>")}, "https://example.com/a")
    assert not page.ok and page.error == HUMAN_CHECK


def test_the_channel_and_the_description_beside_the_video():
    """Some answers have no header for the description; what stands under the video is read then."""
    data = {"videoPrimaryInfoRenderer": {"title": {"runs": [{"text": "At the zoo"}]}, "dateText": {"simpleText": "Apr 23, 2005"}},
            "videoSecondaryInfoRenderer": {"attributedDescription": {"content": "Elephants."}, "owner": {"videoOwnerRenderer": {
                "title": {"runs": [{"text": "Jaw"}]}, "navigationEndpoint": {"browseEndpoint": {"canonicalBaseUrl": "/@jawed"}}}}}}
    page = f"<html><body><script>var ytInitialData = {json.dumps(data)};</script></body></html>"
    found = read_video(page, "https://www.youtube.com/watch?v=jNQXAC9IVRw")
    assert "[Jaw](https://www.youtube.com/@jawed)" in found.markdown and "Elephants." in found.markdown
    del data["videoSecondaryInfoRenderer"]["owner"]["videoOwnerRenderer"]["title"]
    page = f"<html><body><script>var ytInitialData = {json.dumps(data)};</script></body></html>"
    assert "[@jawed](https://www.youtube.com/@jawed)" in read_video(page, "https://www.youtube.com/watch?v=jNQXAC9IVRw").markdown
