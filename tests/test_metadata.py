"""Who wrote a page and when: only what the page itself states."""
import json

import pytest

from pagelamp.core import page_metadata

TEXT = "<p>" + "A long enough paragraph about the subject of this page. " * 8 + "</p>"


def meta(head="", body="", url="https://x.test/a"):
    m = page_metadata(f"<html><head><title>T</title>{head}</head><body><article><h1>T</h1>{body}{TEXT}</article></body></html>", url)
    return m["author"], m["published"], m["updated"]


def ld(**fields):
    return f"<script type='application/ld+json'>{json.dumps({'@type': 'NewsArticle', **fields})}</script>"


def test_structured_data_comes_first():
    head = "<meta name='author' content='webteam'>" + ld(author=[{"@type": "Person", "name": "Ana Lima"}, {"name": "Bo Ek"}],
                                                          datePublished="2024-03-01T23:30:00-05:00", dateModified="2024-04-02")
    assert meta(head) == ("Ana Lima; Bo Ek", "2024-03-01", "2024-04-02")


@pytest.mark.parametrize("author, expected", [
    ({"@type": "Organization", "name": "Example News"}, ""),
    ("By Jeff Foust Monday, November 18", "Jeff Foust"),
    ("https://x.test/authors/1", ""),
    ("admin", ""),
])
def test_author_is_a_name(author, expected):
    assert meta(ld(author=author))[0] == expected


def test_a_change_is_not_a_publication():
    assert meta(body="<p class='meta'>Last updated: <time datetime='2024-05-06'>May 6, 2024</time></p>")[1:] == ("", "2024-05-06")
    assert meta(body="<p class='meta'>Published May 6, 2024</p>")[1:] == ("2024-05-06", "")


def test_a_date_in_an_example_is_not_the_page_s():
    assert meta(body="<pre><code>date = '2021-02-03'</code></pre>")[1:] == ("", "")


def test_the_address_can_say_the_day():
    assert meta(url="https://x.test/2024/05/06/title")[1] == "2024-05-06"


def test_impossible_dates_are_left_out():
    assert meta("<meta property='article:published_time' content='2024-13-45'>")[1] == ""
    assert meta("<meta property='article:published_time' content='2999-01-01'>")[1] == ""


@pytest.mark.parametrize("body, published, updated", [
    ("<div class='entry-meta'><time class='entry-date published updated' datetime='2019-11-18T10:00:00+00:00'>November 18, 2019</time></div>",
     "2019-11-18", ""),
    ("<p class='byline'>Published May 6, 2024 · Updated June 7, 2024</p>", "2024-05-06", "2024-06-07"),
    ("<p class='byline'>Updated: June 7, 2024 | Published: May 6, 2024</p>", "2024-05-06", "2024-06-07"),
    ("<p class='post-date'>November 18th, 2019</p>", "2019-11-18", ""),
    ("<p class='date'>5. März 2024</p>", "2024-03-05", ""),
    ("<p class='date'>le 5 mars 2024</p>", "2024-03-05", ""),
    ("<p class='fecha date'>5 de marzo de 2024</p>", "2024-03-05", ""),
    ("<p class='date'>2024-3-6</p>", "2024-03-06", ""),
    ("<p class='date'>2024年3月6日</p>", "2024-03-06", ""),
    ("<p class='date'>25/12/2023</p>", "2023-12-25", ""),
    ("<p>The storm of November 18, 2019 was the worst one.</p>", "", ""),
    ("<div class='comments'><div class='comment-meta'><time datetime='2020-02-02'>2 Feb 2020</time></div></div>", "", ""),
])
def test_dates_as_pages_write_them(body, published, updated):
    assert meta(body=body)[1:] == (published, updated)


@pytest.mark.parametrize("stated, shown, expected", [
    ("2024-03-06T01:30:00Z", "March 5, 2024", "2024-03-05"),  # 8.30 in the evening in New York
    ("2024-03-06T01:30:00+00:00", "5 March 2024", "2024-03-05"),
    ("2024-03-05T22:30:00Z", "March 6, 2024", "2024-03-06"),
    ("2024-03-06T01:30:00Z", "March 6, 2024", "2024-03-06"),
    ("2024-03-06T01:30:00Z", "", "2024-03-06"),
    ("2024-03-06T11:30:00-05:00", "", "2024-03-06"),
])
def test_the_day_is_the_one_readers_see(stated, shown, expected):
    assert meta(ld(datePublished=stated), f"<p class='byline'>By Ana, {shown}</p>")[1] == expected


@pytest.mark.parametrize("author", ["Sign In", "The Author", "Dec", "View more posts", "ops@x.test", "§ Notes"])
def test_words_of_a_page_are_not_its_author(author):
    assert meta(f"<meta name='author' content='{author}'>")[0] == ""


def test_who_reviewed_a_product_did_not_write_its_page():
    head = "<script type='application/ld+json'>" + json.dumps([
        {"@type": "Product", "name": "Oil", "review": {"@type": "Review", "author": {"name": "Justin"}}},
        {"@type": "Review", "author": {"@type": "Person", "name": "Justin"}}]) + "</script>"
    assert meta(head)[0] == ""


def test_the_front_page_of_a_blog_has_no_author():
    posts = "".join(f"<div class='post'><h2><a href='/{n}'>Post {n}</a></h2><p>by <a rel='author' class='author'>{name}</a></p></div>"
                    for n, name in enumerate(["Ana Lima", "Bo Ek", "Cy Moss", "Di Roe"]))
    assert meta(body=posts)[0] == ""


def test_a_footer_does_not_name_the_author():
    assert meta(body="<p>Text.</p><footer class='footer'><span class='author'>This Page Last</span></footer>")[0] == ""
