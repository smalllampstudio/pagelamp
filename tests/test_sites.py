"""Addresses whose content comes from the place the site keeps for programs. The answers here are made up in the
shape the sites give them; nothing is fetched."""
import asyncio
import gzip
import io
import json
import tarfile
import time

import pytest

from pagelamp import core, sites
from pagelamp.core import Reader, Settings
from pagelamp.formats import convert, kind_of
from pagelamp.sites import Got, NotFound, read_site


def ask(url, answers, status=200, headers=None):
    asked = []

    async def get(address):
        asked.append(address)
        for part, answer in answers.items():
            if part in address:
                body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                return Got(status, body, address, headers or {})
        raise AssertionError(address)

    return asyncio.run(read_site(url, get)), asked


QUESTION = {"title": "Why is a &lt;b&gt; faster?", "body": "<p>Look:</p><pre class='lang-py'><code>x = 1\n</code></pre><h1>Big</h1>",
            "score": 1, "view_count": 20, "tags": ["python"], "creation_date": 1340805096, "answer_count": 2, "question_id": 5,
            "owner": {"display_name": "Ann &amp; Co"}, "comments": [{"body": "Try <code>y</code>", "score": 2, "owner": {"display_name": "Bo"}}],
            "answers": [{"body": "<p>High</p>", "score": 50, "answer_id": 77, "is_accepted": False, "owner": {"display_name": "Cy"}, "creation_date": 1340805096},
                        {"body": "<p>Chosen</p>", "score": 3, "is_accepted": True, "creation_date": 1340805096}]}


def test_a_question_comes_with_its_answers_and_comments():
    found, asked = ask("https://stackoverflow.com/questions/5/why", {"questions/5": {"items": [QUESTION]}})
    text = found.markdown
    assert text.startswith("# Why is a \\<b> faster?")
    assert "```py\nx = 1\n```" in text and "### Big" in text and "- Try `y` (Bo, 2 points)" in text
    assert text.index("## Answer 1 (accepted)") < text.index("Chosen") < text.index("## Answer 2") < text.index("High")
    assert "a deleted user on 2012-06-27 · 3 points" in text and "Ann & Co" in text
    assert found.published == "2012-06-27" and not found.note
    assert all(a.startswith("https://api.stackexchange.com/") and "site=stackoverflow.com" in a for a in asked)


def test_the_address_of_an_answer_leads_to_its_question():
    found, asked = ask("https://math.stackexchange.com/a/77", {"answers/77": {"items": [{"question_id": 5}]}, "questions/5": {"items": [QUESTION]}})
    assert "## Answer 2 (the one the link points to)" in found.markdown
    assert "Chosen" in found.markdown and "site=math.stackexchange.com" in asked[0] and len(asked) == 2


def test_an_answer_named_in_the_address_of_its_question_is_marked():
    for address in ("5/why/77#77", "5/why/77", "5/why#77"):
        found, _ = ask("https://stackoverflow.com/questions/" + address, {"questions/5": {"items": [QUESTION]}})
        assert "## Answer 2 (the one the link points to)" in found.markdown
    found, _ = ask("https://stackoverflow.com/questions/5/why", {"questions/5": {"items": [QUESTION]}})
    assert "the link points to" not in found.markdown


def test_a_question_that_is_gone_is_said_so():
    with pytest.raises(NotFound, match="no such question"):
        ask("https://superuser.com/q/5", {"questions/5": {"items": []}})
    with pytest.raises(NotFound, match="within 24 hours"):
        ask("https://superuser.com/q/5", {"questions/5": {"error_name": "throttle_violation"}}, status=400)
    with pytest.raises(NotFound, match="in about 2 hours"):
        ask("https://superuser.com/q/5", {"questions/5": {"error_name": "throttle_violation", "error_message":
            "too many requests from this IP, more requests available in 6605 seconds"}}, status=400)


@pytest.mark.parametrize("url", [
    "https://stackoverflow.com/questions/tagged/python", "https://stackoverflow.com/", "https://notstackoverflow.com/questions/5",
    "https://www.npmjs.com/search?q=x", "https://docs.google.com/document/d/e/2PACX-1vQabcdefghijklmnop/pub", "https://docs.google.com/forms/d/1BxiMVs0XRA5nFMdKvBdBZjg/edit",
    "https://bsky.app/profile/bsky.app", "https://medium.com/@someone/123", "https://example.com/@someone/12345", "https://example.com/"])
def test_other_addresses_are_read_as_pages(url):
    assert ask(url, {}) == (None, [])


PACKAGE = {"name": "@a/b", "dist-tags": {"latest": "2.0.0"}, "readme": "## Use\n\n`b()`", "time": {"1.0.0": "2020-01-02T00:00:00Z", "2.0.0": "2021-01-02T00:00:00Z"},
           "versions": {"1.0.0": {"description": "Old", "deprecated": "use 2"}, "2.0.0": {"description": "Does b", "license": "MIT", "dependencies": {"c": "^1"}, "repository": {"url": "git+https://github.com/a/b.git"}}}}


def test_a_package():
    found, asked = ask("https://www.npmjs.com/package/@a/b", {"@a%2Fb": PACKAGE})
    assert "- Version: 2.0.0 (released 2021-01-02)" in found.markdown and "- Repository: https://github.com/a/b\n" in found.markdown
    assert "- Dependencies: c ^1" in found.markdown and "## Use" in found.markdown and not found.note
    old, _ = ask("https://www.npmjs.com/package/@a/b/v/1.0.0", {"@a%2Fb": PACKAGE})
    assert "latest is 2.0.0" in old.markdown and "- Deprecated: use 2" in old.markdown and "latest version" in old.note
    with pytest.raises(NotFound, match="no version 9"):
        ask("https://www.npmjs.com/package/@a/b/v/9", {"@a%2Fb": PACKAGE})


def packed(readme, name="package/README.md"):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path, text in (("package/index.js", "x" * 5000), (name, readme)):
            info = tarfile.TarInfo(path)
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
    return out.getvalue()


def test_the_readme_of_a_package_comes_from_the_package_when_the_registry_has_none():
    home = "https://registry.npmjs.org/"
    one = {"dist": {"tarball": home + "b/-/b-2.0.0.tgz", "unpackedSize": 9000}, "repository": "a/b"}
    package = {"dist-tags": {"latest": "2.0.0", "next": "3.0.0"}, "readme": "", "versions": {"2.0.0": one, "3.0.0": one}}
    address = "https://www.npmjs.com/package/b"
    found, _ = ask(address, {"b-2.0.0.tgz": packed("# From the package"), "org/b": package})
    assert "# From the package" in found.markdown and not found.note and "- Repository: https://github.com/a/b\n" in found.markdown
    assert "- Version: 3.0.0, latest is 2.0.0" in ask(address + "/v/next", {".tgz": packed("# P"), "org/b": package})[0].markdown
    # The registry keeps the first 65,536 characters only
    assert ask(address, {".tgz": packed("All of it"), "org/b": {**package, "readme": "y" * 65_536}})[0].markdown.endswith("All of it")
    # Neither there: the repository
    found, asked = ask(address, {".tgz": packed("x", "package/other.md"), "org/b": package, "raw.github": b"# In the repository"})
    assert "# In the repository" in found.markdown and "repository" in found.note and asked[-1].endswith("/a/b/HEAD/README.md")
    found, _ = ask(address, {".tgz": b"", "org/b": package, "HEAD/README.md": b"packages/b/README.md", "packages/b/README.md": b"# Behind a link"})
    assert "# Behind a link" in found.markdown
    broken, _ = ask(address, {".tgz": b"no archive", "org/b": package, "raw.github": b""})
    assert "sends no README" in broken.note and "has no README" not in broken.markdown
    with pytest.raises(NotFound, match="removed from npm"):
        ask(address, {"org/b": {"time": {"unpublished": {}}}})


def test_a_package_with_too_many_versions_is_asked_for_in_parts():
    async def get(address):
        if address == "https://registry.npmjs.org/b":
            raise sites.TryPage  # larger than we read
        return Got(200, json.dumps({"latest": "2.0.0"} if address.endswith("/dist-tags") else {"description": "Does b", "version": "2.0.0"}).encode(), address)

    found = asyncio.run(read_site("https://www.npmjs.com/package/b", get))
    assert "- Version: 2.0.0\n" in found.markdown and "Does b" in found.markdown


def test_a_package_made_to_break_its_reader(monkeypatch):
    header = tarfile.TarInfo("././@LongLink")
    header.type, header.size = tarfile.GNUTYPE_LONGNAME, 1
    out = io.BytesIO()
    with gzip.open(out, "wb") as packed_file:
        packed_file.write((header.tobuf(tarfile.GNU_FORMAT) + b"a" * 512) * 2000)
    assert sites._readme_in(out.getvalue()) == ""
    begun = time.monotonic()
    for part in ("![](", "![", "![a](b(", "[a](", "![](a(b)"):
        core.markdown_links(part * 100_000, "https://example.com/")
    assert time.monotonic() - begun < 10


def test_a_homepage_without_https_is_not_a_repository():
    one = {"homepage": "example.com/docs", "repository": "http://github.com/a/b"}
    text = ask("https://www.npmjs.com/package/b", {"org/b": {"dist-tags": {"latest": "1.0.0"}, "readme": "x", "versions": {"1.0.0": one}}})[0].markdown
    assert "- Homepage: example.com/docs\n" in text and "- Repository: https://github.com/a/b\n" in text


def test_a_small_package_that_unpacks_to_a_huge_one(monkeypatch):
    monkeypatch.setattr(sites, "_MOST_UNPACKED", 3000)
    assert sites._readme_in(packed("# Late")) == ""


def test_google_files_come_as_files():
    name = {"content-disposition": "attachment; filename*=UTF-8''My%20plan.xlsx"}
    found, asked = ask("https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqpt/edit?gid=0#gid=0", {"export?format=xlsx": b"PK.."}, headers=name)
    assert (found.file, found.kind, found.title) == (b"PK..", "xlsx", "My plan") and len(asked) == 1
    with_pictures = b"Text ![][image1] and ![A cat][image2]\n\n[image1]: <data:image/png;base64,AAAA>\n\n[image2]: <data:image/png;base64,BBBB>"
    assert ask("https://docs.google.com/document/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqpt/edit", {"export?format=md": with_pictures})[0].file.strip() == b"Text (picture) and (picture: A cat)"
    with pytest.raises(NotFound, match="not shared"):
        ask("https://docs.google.com/document/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqpt/edit", {"export?format=md": b"<html>"}, status=401)
    assert ask("https://docs.google.com/document/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqpt/edit", {"export?format=md": b"<html>Sign in"})[0] is None


def post(text, name="ann", labels=(), **more):
    return {"author": {"did": name, "handle": name + ".example", "displayName": name.title(), "labels": [{"val": v} for v in labels]},
            "record": {"text": text, "createdAt": "2026-01-02T03:04:05Z", **more.pop("record", {})}, **more}


def test_a_post_on_bluesky():
    link = {"index": {"byteStart": 5, "byteEnd": 9}, "features": [{"uri": "https://example.com/full"}]}
    thread = {"post": post("é → here [x]\n# not a heading", likeCount=3, replyCount=9, record={"facets": [{**link, "index": {"byteStart": 7, "byteEnd": 11}}]},
                           embed={"images": [{"alt": "A cat"}]}),
              "replies": [{"post": post("Yes", "bo")}, {"post": post("Secret", "cy", ["!no-unauthenticated"])}]}
    found, _ = ask("https://bsky.app/profile/ann.example/post/3abc", {"getPostThread": {"thread": thread}})
    assert "é → [here](https://example.com/full) \\[x\\]  \n\\# not a heading" in found.markdown
    assert "Picture: A cat" in found.markdown and "**Bo (@bo.example)**" in found.markdown and "Secret" not in found.markdown
    assert found.note == "1 of 9 replies are shown"
    with pytest.raises(NotFound, match="signed in"):
        ask("https://bsky.app/profile/cy.example/post/3abc", {"getPostThread": {"thread": {"post": post("Secret", "cy", ["!no-unauthenticated"])}}})


def test_a_thread_on_bluesky_is_read_to_its_end():
    def reply(n, more=(), name="ann", **counts):
        return {"post": post(f"Part {n}", name, uri=f"at://ann/{n}", record={"createdAt": f"2026-01-02T03:04:{n:02}Z"}, **counts), "replies": list(more)}

    first = {"post": post("Part 1", replyCount=3), "replies": [reply(9), reply(8, name="bo"), reply(2, [reply(3, replyCount=1)])]}
    found, asked = ask("https://bsky.app/profile/ann.example/post/3abc", {"ann%2F3&": {"thread": reply(3, [reply(4)])}, "3abc": {"thread": first}})
    text = found.markdown
    assert [text.index(f"Part {n}") for n in (1, 2, 3, 4)] < [text.index("## Replies")] and text.count("Part 2") == 1
    assert text.index("## Replies") < text.index("Part 9") < text.index("Part 8") and len(asked) == 2 and not found.note
    beside = {"post": post("Part 1"), "replies": [reply(2, [reply(3, name="ann"), reply(4), reply(5, [reply(6)])])]}
    found, _ = ask("https://bsky.app/profile/ann.example/post/3abc", {"getPostThread": {"thread": beside}})
    places = [found.markdown.index(f"Part {n}") for n in (1, 2, 3, 4, 5, 6)]
    assert places == sorted(places)
    two = {"post": post("Part 1"), "replies": [reply(2, [reply(3, [reply(4), reply(5)]), reply(6, [reply(7, [reply(8)])])])]}
    text = ask("https://bsky.app/profile/ann.example/post/3abc", {"getPostThread": {"thread": two}})[0].markdown
    assert all(text.count(f"Part {n}") == 1 for n in range(1, 9))
    endless = reply(5, [reply(5, replyCount=1)])
    found, asked = ask("https://bsky.app/profile/ann.example/post/3abc", {"getPostThread": {"thread": endless}})
    assert len(asked) == 6 and "may go on" in found.note


def test_every_post_of_a_long_thread():
    def tree(n, depth=10):
        more = [tree(n + 1, depth - 1)] if n < 45 and depth else []
        return {"post": post(f"Part {n}.", uri=f"at://ann/{n}", replyCount=int(n < 45)), "replies": more}

    async def get(address):
        n = int(address.split("ann%2F")[1].split("&")[0]) if "ann%2F" in address else 1
        return Got(200, json.dumps({"thread": tree(n)}).encode(), address)

    found = asyncio.run(read_site("https://bsky.app/profile/ann.example/post/3abc", get))
    assert all(f"Part {n}." in found.markdown for n in range(1, 46)) and not found.note


def test_bluesky_is_busy():
    busy, _ = ask("https://bsky.app/profile/ann.example/post/3abc", {"getPostThread": {"error": "RateLimitExceeded"}}, status=429)
    assert busy is None  # the page is read
    with pytest.raises(NotFound, match="no such post"):
        ask("https://bsky.app/profile/ann.example/post/3abc", {"getPostThread": {"error": "NotFound"}}, status=400)


def test_pictures_beside_a_post():
    view = {"images": [{"alt": "A\ncat", "fullsize": "https://cdn.example/a b.jpg"}, {"alt": "", "fullsize": "javascript:x"}]}

    async def get(address):
        return Got(200, json.dumps({"thread": {"post": post("Hi", embed=view)}}).encode(), address)

    text = asyncio.run(read_site("https://bsky.app/profile/ann.example/post/3abc", get, True)).markdown
    assert "![A cat](https://cdn.example/a%20b.jpg)" in text and "Picture: no description" in text
    question = {**QUESTION, "body": '<p>See</p><p><img src="https://i.example/p.png" alt="the full error text"></p>'}

    async def stack(address):
        return Got(200, json.dumps({"items": [question]}).encode(), address)

    assert "![the full error text](https://i.example/p.png)" in asyncio.run(read_site("https://stackoverflow.com/q/5", stack, True)).markdown
    assert "i.example" not in asyncio.run(read_site("https://stackoverflow.com/q/5", stack)).markdown


def test_a_post_on_any_mastodon_server():
    toot = {"content": "<p>Hello <a href='https://example.com'>there</a></p>", "created_at": "2026-01-02T03:04:05Z", "account": {"display_name": "Ann", "acct": "ann"},
            "media_attachments": [{"type": "image", "description": "A cat"}], "favourites_count": 2}
    reply = {**toot, "content": "<p>Hi</p>", "spoiler_text": "Food", "media_attachments": []}
    found, asked = ask("https://social.example/@ann/115000000000000000", {"/context": {"ancestors": [], "descendants": [reply]}, "statuses/115000000000000000": toot})
    assert "Hello [there](https://example.com)" in found.markdown and "Image: A cat" in found.markdown and "Content warning: Food" in found.markdown
    alone, _ = ask("https://social.example/@ann/115000000000000000", {"/context": b"busy", "statuses/115000000000000000": {**toot, "replies_count": 4}})
    assert "Hello" in alone.markdown and "did not send the posts around" in alone.note
    some, _ = ask("https://social.example/@ann/115000000000000000", {"/context": {"descendants": [reply]}, "statuses/115000000000000000": {**toot, "replies_count": 4}})
    assert some.note == "1 of 4 replies are shown"
    # Another program with addresses like these: read the page
    assert ask("https://social.example/@ann/115000000000000000", {"statuses": b"<html>"})[0] is None


def test_typed_text_stays_what_it_is():
    assert sites._plain("a_b *c*\r\n1. x\n- y https://example.com/a_b*c\n\nz") == "a\\_b \\*c\\*  \n1\\. x  \n\\- y https://example.com/a_b*c\n\nz"


def test_an_answer_in_a_new_shape_does_not_break_the_reading():
    assert ask("https://stackoverflow.com/questions/5", {"questions/5": {"items": ["x"]}})[0] is None
    assert ask("https://www.npmjs.com/package/b", {"/b": []})[0] is None


NOTEBOOK = {"nbformat": 4, "metadata": {"language_info": {"name": "python"}}, "cells": [
    {"cell_type": "markdown", "source": ["# Title\n", "Text ![p](attachment:a.png)"]},
    {"cell_type": "code", "source": "print('```')", "outputs": [{"output_type": "stream", "text": ["a\n", "b\n"]}, {"output_type": "display_data", "data": {"image/png": "AAAA", "text/plain": "<Figure>"}},
                                                               {"output_type": "error", "ename": "E", "evalue": "v", "traceback": ["\x1b[31mE: v\x1b[0m"]}]},
    {"cell_type": "code", "source": "", "outputs": []}]}


def test_a_notebook():
    body = json.dumps(NOTEBOOK).encode()
    assert kind_of(body, "text/plain", "https://example.com/a.ipynb") == "notebook" == kind_of(body, "", "file:///a.ipynb")
    text, title = convert("notebook", body)
    assert title == "Title" and "Text (picture: p)" in text and "````python\nprint('```')\n````" in text
    assert "Output:\n\n```text\na\nb\n```" in text and "(picture) <Figure>" in text and "E: v" in text and "\x1b" not in text and "AAAA" not in text
    old = {"worksheets": [{"cells": [{"cell_type": "heading", "level": 2, "source": "Old"}, {"cell_type": "code", "input": "1", "outputs": [{"output_type": "pyout", "text": ["1"]}]}]}]}
    assert convert("notebook", json.dumps(old).encode())[0].startswith("## Old\n\n```python\n1\n```")
    with pytest.raises(ValueError):
        convert("notebook", b'{"a": 1}')


def test_notebooks_on_github_and_colab_come_from_the_file():
    raw = "https://raw.githubusercontent.com/o/r/main/a%20b.ipynb"
    for url in ("https://github.com/o/r/blob/main/a%20b.ipynb", "https://colab.research.google.com/github/o/r/blob/main/a%20b.ipynb", "https://nbviewer.org/github/o/r/blob/main/a%20b.ipynb"):
        assert core.github_raw_url(url) == raw


def test_robots_txt_is_followed_at_the_other_place_too(monkeypatch):
    asked = []

    async def allowed(self, url):
        asked.append(url)
        return False

    async def download(self, *a, **k):
        raise AssertionError("nothing may be fetched")

    monkeypatch.setattr(Reader, "allowed_by_robots", allowed)
    monkeypatch.setattr(Reader, "_download", download)

    async def go():
        async with Reader(Settings(allow_private_hosts=True)) as reader:
            return await reader.read("https://stackoverflow.com/questions/5")

    page = asyncio.run(go())
    assert not page.ok and page.mode == "robots" and "save it in your browser" in page.error
    assert asked[0].startswith("https://api.stackexchange.com/")


def test_the_parts_of_a_gitlab_page():
    assert sites.part_to_read("https://gitlab.com/a/b") and sites.part_to_read("https://gitlab.com/a/b/c?x=1")
    assert sites.part_to_read("https://gitlab.com/a/b/-/blob/main/x.go")
    for url in ("https://gitlab.com/a", "https://gitlab.com/explore/projects", "https://gitlab.com/a/b/-/issues/1", "https://example.com/a/b"):
        assert sites.part_to_read(url) is None


def test_a_long_discussion_says_what_is_behind_load_more(monkeypatch):
    html = "<html><body><main><h1>Bug</h1>" + "<p>It breaks when the lamp is on, every single time that it happens.</p>" * 9 + "<div>356 remaining items</div></main></body></html>"
    page = Reader._to_page(html, "https://github.com/o/r/issues/1", "http", core.Want())
    assert page.note.startswith("356 more comments")
    assert not Reader._to_page(html, "https://example.com/1", "http", core.Want()).note
