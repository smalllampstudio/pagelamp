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
