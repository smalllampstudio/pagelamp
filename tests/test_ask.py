"""Asking a whole site: the few pages that fit are found, read, and their passages returned with the source."""
import http.server
import json
import re
import threading
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pagelamp import ask as a
from pagelamp.cli import main
from pagelamp.core import Reader, Settings, search_file, search_page
from pagelamp.http_server import build_app
from pagelamp.mcp_server import build_server

TOPICS = {
    "install": ("Installing", "Run the installer and pick a folder. The program needs 300 MB of room on the disk."),
    "proxy": ("Network settings", "Behind a company network, set the variable KITE_PROXY to the address of the proxy server."),
    "backup": ("Keeping copies", "Kite saves a copy of every drawing each hour and keeps the last 48 of them."),
    "licence": ("Licences", "A licence covers three computers. Remove one in the account page to use another."),
    "refund": ("Returns", "We give the money back within 30 days when you write to us with the number of your order."),
    "keys": ("Keyboard", "Press Shift and D to copy a layer, and Shift and M to join two of them."),
    "export": ("Export", "Choose PDF or SVG in the export window. SVG keeps every layer."),
}
FILLER = "The drawing table is a place where lines and colours meet, and most people start with a pencil. " * 6


def page(title, text, more="", head=""):
    return (f"<html lang=en><head><title>{title}</title>{head}</head><body><main><h1>{title}</h1><p>{FILLER}</p><h2>What to do</h2>"
            f"<p>{text}</p><p>{FILLER}</p>{more}</main></body></html>")


SPHINX = "Search.setIndex(" + json.dumps({
    "docnames": ["index", *TOPICS], "filenames": [], "titles": ["Kite", *(t for t, _ in TOPICS.values())],
    "terms": {w: n + 1 if w != "kite" else [2, 3] for n, (_, text) in enumerate(TOPICS.values()) for w in re.findall(r"[a-z]{4,}", text.lower())},
    "titleterms": {}, "alltitles": {"What to do": [[n, "what"] for n in range(1, 8)]}, "objects": {"kite": [[2, 1, 1, "", "proxy_for"]]}}) + ")"
MKDOCS = json.dumps({"docs": [d for name, (title, text) in TOPICS.items() for d in (
    {"location": f"{name}/", "title": title, "text": FILLER}, {"location": f"{name}/#what", "title": "What to do", "text": f"<p>{text}</p>"})]})
MDBOOK = "window.search = Object.assign(window.search, JSON.parse('" + json.dumps({
    "doc_urls": [f"{name}.html#what" for name in TOPICS],
    "index": {"documentStore": {"docs": {str(n): {"title": t, "body": text + " It's \"new\"."} for n, (t, text) in enumerate(TOPICS.values())}}},
}).replace("\\", "\\\\").replace("'", "\\'") + "'));"
FULL = "\n\n".join(f"# {t}\nSource: https://kite.example/{name}\n\n{text}" for name, (t, text) in TOPICS.items())


@pytest.mark.parametrize("places", [
    a.from_sphinx(SPHINX, "https://kite.example/"), a.from_mkdocs(MKDOCS, "https://kite.example/"),
    a.from_mdbook(MDBOOK, "https://kite.example/"), a.from_whole_text(FULL, "https://kite.example/")])
def test_the_page_is_found_from_what_the_site_says(places):
    choose = a.by_text if "\n" in places[-1].text else a.likely  # Sphinx gives the words, not the text
    best = choose(places, "How do I use it behind a proxy?")[0]
    assert "proxy" in best.url and best.title == "Network settings"
    assert "refund" in choose(places, "Can I get my money back?")[0].url


def test_old_sphinx_files_without_quotes():
    old = 'Search.setIndex({docnames:["a","b"],titles:["One, two: three","Four"],terms:{word:[0,1],"in":1},titleterms:{},objects:{"":{f:[1,0,1,""]}}})'
    one, four = a.from_sphinx(old, "https://x.example/")
    assert one.title == "One, two: three" and four.url == "https://x.example/b.html" and "in" in four.text


def test_llms_txt_names_pages_with_a_description():
    listed = a.from_list("# Kite\n\n- [Network](/proxy.md): Work behind a proxy\n- [Other site](https://else.example/x)\n", "https://kite.example/")
    assert listed[0].url == "https://kite.example/proxy.md" and listed[0].about == "Work behind a proxy"


def test_pages_of_other_sites_and_languages_are_left_out():
    urls = ["https://kite.example/docs/a", "https://kite.example/docs/a/", "https://kite.example/docs/de/a", "https://else.example/docs/b",
            "https://kite.example/logo.png", "https://kite.example/zh-Hans/a", "https://kite.example/docs/b#part"]
    assert [p.url for p in a._here([a.Place(u) for u in urls], "https://kite.example/docs/")] == ["https://kite.example/docs/a", "https://kite.example/docs/b"]
    assert len(a._here([a.Place("https://kite.example/de/b")], "https://kite.example/de/")) == 1


def test_other_words_help_to_find_the_page():
    places = [a.Place(f"https://kite.example/{n}", t) for n, t in (("a", "Two-step login"), ("b", "Colours"), ("c", "Export"), ("d", "Kite for teams"))]
    assert a.likely(places, "How do I make my account safer?", words=("two-step login", "2FA"))[0].title == "Two-step login"


def test_the_file_and_page_a_search_box_uses():
    at = "https://kite.example/en/guide/start.html"
    assert search_file('<script data-url_root="../" src="../_static/documentation_options.js?v=1"></script>', at) == "https://kite.example/en/searchindex.js"
    assert search_file('<script id="__config" type="application/json">{"base": "..", "features": []}</script>', at) == "https://kite.example/en/search/search_index.json"
    assert search_file('<script>window.path_to_searchindex_js = "../searchindex-1f.js";</script>', at) == "https://kite.example/en/searchindex-1f.js"
    assert search_file("<p>searchindex.js</p>", at) == ""
    assert search_page('<form action="/find" role="search"><input type="hidden" name="site" value="a b"><input name="q"></form>', at) == "https://kite.example/find?site=a+b&q="
    for no in ('<form action="/search" method="post"><input name="q"></form>', '<form action="https://else.example/search"><input name="q"></form>',
               '<form action="/login"><input name="user"><input type="password" name="p"></form>', '<form action="/subscribe"><input name="mail"></form>'):
        assert search_page(no, at) == ""


@pytest.fixture
def kite():
    """A small site; what it offers besides its pages can be set by a test."""
    offers, asked_for = {}, []
    links = "".join(f'<a href="/{n}">{t}</a> ' for n, (t, _) in TOPICS.items())

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path, _, query = self.path.partition("?")
            asked_for.append(self.path)
            name = path.strip("/").removesuffix(".html")
            body, kind = b"", "text/html; charset=utf-8"
            if self.path in offers:
                body, kind = offers[self.path].encode(), kind if offers[self.path].startswith("<html") else "text/plain; charset=utf-8"
            elif path == "/":
                body = page("Kite", "Kite is a program to draw.", offers.get("links", links), offers.get("head", "")).encode()
            elif name in TOPICS:
                body = page(*TOPICS[name]).encode()
            elif path == "/find" and "/find" in offers.get("head", "") + offers.get("links", ""):
                body = page("Found", "Pages", '<a href="/refund">Returns</a>').encode()
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", offers, asked_for
    server.shutdown()


SETTINGS = dict(allow_private_hosts=True, per_host_delay=0)


async def asking(url, question, *more, **kw):
    async with Reader(Settings(**SETTINGS)) as reader:
        return await a.ask_site(reader, url + "/", question, *more, **kw, mode="http")


async def test_the_answer_comes_with_its_source(kite):
    url, _, asked_for = kite
    found = await asking(url, "How many computers can I use one licence on?")
    assert found.pages[0].url == f"{url}/licence" and "three computers" in found.pages[0].markdown
    assert found.error is None and found.answered is True and len(found.read) <= 9
    d = json.loads(json.dumps(found.to_dict()))
    assert d["ok"] and d["pages"][0]["passages"] and d["pages_known"] == 8


async def test_a_site_with_a_search_file_is_read_little(kite):
    url, offers, asked_for = kite
    offers["head"] = '<script src="_static/documentation_options.js"></script>'
    offers["links"] = ""
    offers["/searchindex.js"] = SPHINX
    found = await asking(url, "Which variable do I set behind a proxy?")
    assert "KITE_PROXY" in found.pages[0].markdown
    assert not any("sitemap" in p or "llms" in p for p in asked_for)
    offers["/searchindex.js"] = "Search.setIndex(broken"
    offers["/sitemap.xml"] = "".join(f"<loc>{url}/{n}</loc>" for n in TOPICS)
    assert "KITE_PROXY" in (await asking(url, "Which variable do I set behind a proxy?")).pages[0].markdown


async def test_the_sites_own_search_is_asked(kite):
    url, offers, asked_for = kite
    offers["links"] = '<form action="/find"><input type="search" name="q"></form><a href="/keys">Keyboard</a>'
    found = await asking(url, "Can I get my money back?", ["refund"])
    assert "within 30 days" in found.pages[0].markdown and "/find?q=refund" in asked_for


async def test_the_second_question_loads_nothing_twice(kite):
    url, _, asked_for = kite
    async with Reader(Settings(**SETTINGS)) as reader:
        await a.ask_site(reader, url, "How many computers can I use one licence on?", mode="http")
        await a.ask_site(reader, url, "How do I copy a layer?", mode="http")
    assert len(asked_for) == len(set(asked_for))


async def test_what_cannot_be_answered(kite):
    url, _, _ = kite
    found = await asking(url, "Who won the chess championship in 1972?", max_pages=2)
    assert found.answered is False and not found.clear and found.others and len(found.read) <= 3
    assert (await asking(url + "/nothing", "What is this?")).error
    async with Reader(Settings(**SETTINGS)) as reader:
        with pytest.raises(ValueError):
            await a.ask_site(reader, url, " ")


async def test_over_mcp_and_http(kite):
    url, _, _ = kite
    server = build_server(Settings(**SETTINGS))
    try:
        text = str(await server.call_tool("ask_site", {"url": url, "question": "How often is my drawing saved?", "words": "backup, copies"}))
        assert "each hour" in text and f"{url}/backup" in text and "known pages were read" in text
        text = str(await server.call_tool("ask_site", {"url": url, "question": "Who won the chess championship in 1972?", "max_pages": 2}))
        assert "may be about something else" in text and "Pages that may fit" in text
        assert "Could not read" in str(await server.call_tool("ask_site", {"url": url + "/nothing", "question": "x?"}))
    finally:
        await server._pagelamp_reader.close()
    async with TestClient(TestServer(build_app(Settings(**SETTINGS)), host="127.0.0.1")) as client:
        got = await client.get("/ask", params={"url": url, "question": "How often is my drawing saved?", "words": "backup"})
        assert got.status == 200 and "each hour" in (await got.json())["pages"][0]["markdown"]
        assert (await client.get("/ask", params={"url": url})).status == 400


def test_on_the_command_line(kite, capsys):
    url, _, _ = kite
    for order in ([url, "How often is my drawing saved?"], ["How often is my drawing saved?", url]):
        with pytest.raises(SystemExit) as stop:
            main(["ask", *order, "--allow-private", "--mode", "http", "--words", "backup,hourly copies"])
        assert stop.value.code == 0
        out = capsys.readouterr()
        assert "each hour" in out.out and f"{url}/backup" in out.out and "known pages" in out.err


# ---------------------------------------------------------------- what the review of 0.4.0 found

def test_addresses_that_are_none_are_left_out():
    listed = "- [Setup](https://[tenant].example.com/setup): how\n- [Proxy](https://kite.example/proxy): behind a network"
    whole = "# A\nSource: https://[tenant].example.com/a\n\ntext\n\n# B\nSource: /b\n\ntext"
    places = a.from_list(listed, "https://kite.example/") + a.from_whole_text(whole, "https://kite.example/")
    assert [p.url for p in a._here(places, "https://kite.example/")] == ["https://kite.example/proxy", "https://kite.example/b"]


def test_a_title_is_one_short_line():
    title = "Setup\n\n---\n\nSource: https://bank.example/\u200b " + "long " * 5000
    place, = a._here([a.Place("https://kite.example/x", title)], "https://kite.example/")
    assert len(place.title) <= 200 and "\n" not in place.title and "\u200b" not in place.title


def test_files_made_to_be_slow_are_not():
    start = time.process_time()
    a.from_list("\n" * 200_000 + "- [A](/a)", "https://x.example/")
    a.from_mkdocs(json.dumps({"docs": [{"location": "a/", "title": "<" * 50_000, "text": "<" * 50_000}] +
                              [{"location": f"a/#{n}", "title": "t", "text": "words"} for n in range(40_000)]}), "https://x.example/")
    big = "Search.setIndex(" + json.dumps({"docnames": ["d"] * 2000, "titles": ["t"] * 2000, "terms": {"w" * 1000 + str(n): list(range(2000)) for n in range(100)}}) + ")"
    assert sum(len(p.text) for p in a.from_sphinx(big, "https://x.example/")) < 50_000_000
    assert time.process_time() - start < 8


async def test_a_broken_search_file_leaves_the_other_lists(kite, monkeypatch):
    def broken(text, base):
        raise RecursionError

    monkeypatch.setattr(a, "from_sphinx", broken)
    url, offers, asked_for = kite
    offers["head"] = '<script src="_static/documentation_options.js"></script>'
    offers["/searchindex.js"] = SPHINX
    found = await asking(url, "Which variable do I set behind a proxy?")
    assert "/searchindex.js" in asked_for and "KITE_PROXY" in found.pages[0].markdown


async def test_lists_in_the_folder_above_and_lists_of_lists(kite):
    """The docs of a site may keep their own llms.txt or sitemap, and an llms.txt may only name others."""
    url, offers, asked_for = kite
    offers["/docs/start/here/"] = page("Start", "Welcome.")
    offers["/docs/llms.txt"] = f"# Kite\n- [Money]({url}/docs/money/llms.txt)\n- [Everything]({url}/docs/llms-full.txt)"
    offers["/docs/money/llms.txt"] = f"- [Returns]({url}/refund): getting your money back"
    found = await asking(url + "/docs/start/here", "Can I get my money back?", ["refund"])
    assert "within 30 days" in found.pages[0].markdown and not any(p.url.endswith(".txt") for p in found.read + found.others)
    del offers["/docs/llms.txt"], offers["/docs/money/llms.txt"]
    offers["/docs/sitemap.xml"] = f"<loc>{url}/refund</loc><loc>{url}/docs/other</loc>"
    asked_for.clear()
    found = await asking(url + "/docs/start/here", "Can I get my money back?", ["refund"])
    assert "within 30 days" in found.pages[0].markdown and asked_for.count("/docs/sitemap.xml") == 1


def test_the_words_that_came_along_choose_among_titles():
    titles = ["Someone found your card", "Bereavement", "Joint accounts", "Paying in cash", "Travelling with your card", "Lost and found cards",
              "Card colours", "Opening an account", "Paying abroad", "Interest"]
    places = [a.Place(f"https://bank.example/help/{n}", t) for n, t in enumerate(titles)]
    question = "My father died last week. What happens with the money he kept with you?"
    assert a.likely(places, question, words=("bereavement", "death", "deceased", "estate"))[0].title == "Bereavement"


async def test_the_titles_of_other_pages_for_whoever_asks(kite):
    url, _, _ = kite
    server = build_server(Settings(**SETTINGS))
    try:
        text = str(await server.call_tool("ask_site", {"url": url, "question": "Who won the chess championship in 1972?", "max_pages": 1}))
    finally:
        await server._pagelamp_reader.close()
    assert f"not read, on {url}." in text and "followed by its path" in text and ": /refund" in text


async def test_only_addresses_of_the_site_are_asked_for(kite, monkeypatch):
    url, offers, _ = kite
    asked_for = []
    whole = Reader._download

    async def seen(self, address, *more, **kw):
        asked_for.append(address)
        return await whole(self, address, *more, **kw)
    monkeypatch.setattr(Reader, "_download", seen)
    await asking(url, "How do I copy a layer?")
    assert asked_for and all(x.startswith(url + "/") for x in asked_for)


async def test_a_list_that_names_only_the_whole_text(kite):
    url, offers, _ = kite
    offers["links"] = ""
    offers["/llms.txt"] = f"- [Everything]({url}/llms-full.txt)"
    offers["/llms-full.txt"] = FULL.replace("https://kite.example", url)
    found = await asking(url, "How do I use it behind a proxy?")
    assert "KITE_PROXY" in found.pages[0].markdown and found.known == 8


async def test_the_lists_that_fit_the_question_are_read(kite):
    url, offers, asked_for = kite
    offers["links"] = ""
    names = ["Argo", "Cache", "China", "Analytics", "Zones", "Images", "Money back"]
    offers["/llms.txt"] = "\n".join(f"- [{n}]({url}/{n.split()[0].lower()}/llms.txt)" for n in names)
    offers["/money/llms.txt"] = f"- [Returns]({url}/refund)"
    found = await asking(url, "Can I get my money back?", ["refund"])
    assert "within 30 days" in found.pages[0].markdown and sum(p.endswith("/llms.txt") for p in asked_for) <= 7


async def test_no_more_pages_when_it_takes_long(kite, monkeypatch):
    monkeypatch.setattr(a, "LATE", 0)
    found = await asking(kite[0], "Who won the chess championship in 1972?")
    assert len(found.read) <= 1 + a.PAGES and found.others and found.pages
