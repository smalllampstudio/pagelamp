"""Which pages are read as one story, and which come whole: discussions, front pages, shops."""
import pytest

from test_docs_sites import HOST, Host, reader  # noqa: F401

P = ["The council voted on Tuesday to rebuild the old bridge, after two years of talks about its cost and its place in the town.",
     "Work starts in March and is planned to take eleven months, with one lane left open for buses and for people on foot.",
     "Shops on both banks said they expect a hard summer, and the town has set aside money for those that lose customers.",
     "The first drawings show a wider path on the north side, new lamps and a place to sit above the middle of the river."]
STORY = "".join(f"<p>{p}</p>" for p in P * 2)
ARTICLE = '<meta property="og:type" content="article"><meta property="article:published_time" content="2026-03-02T08:00:00Z">'
SAID = "I walk over that bridge every morning and will miss it for a while, but it had to be done at some point."


def page(body, head=""):
    menu = "".join(f'<li><a href="/m{n}">Part {n}</a></li>' for n in range(6))
    return (f"<html><head><title>Bridge</title>{head}</head><body><nav><ul>{menu}</ul></nav>{body}"
            "<footer><p>All rights reserved</p></footer></body></html>")


async def read(reader, address, html):  # noqa: F811
    reader.serve(Host({address.split('?')[0]: html}))
    result = await reader.read(HOST + address, mode="http")
    assert result.ok and "Part 3" not in result.markdown and "All rights" not in result.markdown
    return result.markdown


@pytest.mark.parametrize("address, head", [("/2026/03/02/bridge", ARTICLE), ("/blog/the-old-bridge-is-rebuilt", ""), ("/bridge", ARTICLE)])
async def test_a_story_comes_without_comments_and_other_stories(reader, address, head):  # noqa: F811
    text = await read(reader, address, page(
        f"<main><article><h1>Bridge to be rebuilt</h1>{STORY}</article><section id='comments'><h2>2 comments</h2>"
        f"<div class='comment'><p>{SAID}</p></div><div class='comment'><p>{SAID}</p></div></section>"
        "<article class='card'><h2><a href='/x'>Museum opens late</a></h2><p>The museum stays open until ten on Fridays from now on.</p></article></main>", head))
    assert all(p in text for p in P)
    assert "every morning" not in text and "Museum" not in text


@pytest.mark.parametrize("address, head", [
    ("/t/the-old-bridge-is-rebuilt/12", ARTICLE), ("/forum/bridge", ARTICLE),
    ("/bridge", ARTICLE + '<script type="application/ld+json">{"@type":"DiscussionForumPosting"}</script>')])
async def test_a_discussion_keeps_its_replies(reader, address, head):  # noqa: F811
    replies = "".join(f"<article class='post'><div class='comment'><p>Reply {n}: {SAID}</p></div></article>" for n in range(4))
    text = await read(reader, address, page(f"<main><h1>Bridge</h1><article class='post'><p>{P[0]}</p></article>{replies}</main>", head))
    assert P[0] in text and [n for n in range(4) if f"Reply {n}: {SAID}" in text] == [0, 1, 2, 3]


@pytest.mark.parametrize("address", ["/", "/category/town", "/blog/", "/news?page=2", "/tag/bridge/"])
async def test_a_page_of_many_stories_comes_whole(reader, address):  # noqa: F811
    cards = "".join(f"<article><h2><a href='/s{n}'>Story number {n}</a></h2><p>{P[n % 4]}</p></article>" for n in range(8))
    text = await read(reader, address, page(f"<main><h1>Town news</h1>{cards}</main>", ARTICLE))
    assert [n for n in range(8) if f"Story number {n}]({HOST}/s{n})" in text] == list(range(8))


@pytest.mark.parametrize("address, head", [
    ("/products/bridge-lamp", ARTICLE), ("/bridge-lamp", ARTICLE + '<meta property="product:price:amount" content="39.99">'),
    ("/2026/03/bridge-lamp", "")])
async def test_a_thing_for_sale_keeps_its_price_and_table(reader, address, head):  # noqa: F811
    text = await read(reader, address, page(
        f"<main><div class='gallery'><h1>Bridge lamp</h1><div class='buy'><span class='price'>$39.99</span><button>Add to cart</button></div></div>"
        f"<div>{STORY}</div><div class='specs'><table><tr><th>Height</th><th>Weight</th></tr><tr><td>31 cm</td><td>900 g</td></tr></table></div></main>", head))
    assert "$39.99" in text and "| 31 cm | 900 g |" in text and P[3] in text


async def test_a_gallery_that_calls_itself_an_article(reader):  # noqa: F811
    cards = "".join(f"<div class='card'><h2><a href='/s{n}'>Bridge number {n}</a></h2><p>Built in {1900 + n}, stone.</p></div>" for n in range(30))
    text = await read(reader, "/bridges-of-the-county", page(f"<main><h1>Bridges</h1><p>{P[0]}</p>{cards}</main>", ARTICLE))
    assert len([n for n in range(30) if f"Bridge number {n}]" in text]) == 30
