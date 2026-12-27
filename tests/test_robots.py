"""robots.txt rules, with the examples of RFC 9309 and what real files hold."""
import pytest

from pagelamp.robots import Robots


@pytest.mark.parametrize("rules,path,allowed", [
    ("Disallow: /*/private/", "/en/private/x", False),
    ("Disallow: /*/private/", "/private/x", True),
    ("Disallow: /*.php$", "/a.php", False),
    ("Disallow: /*.php$", "/a.php?x=1", True),
    ("Disallow: /*", "/anything", False),
    ("Disallow: /", "/", False),
    ("Disallow:", "/anything", True),
    ("Disallow: /*?sort=", "/list?page=2&sort=up", True),
    ("Disallow: /*sort=", "/list?page=2&sort=up", False),
    ("Disallow: /shop\nAllow: /shop/help", "/shop/help/1", True),
    ("Allow: /shop\nDisallow: /shop/cart", "/shop/cart", False),
    ("Disallow: /page\nAllow: /page", "/page", True),
    ("Disallow: /~joe", "/%7Ejoe/a", False),
    ("Disallow: /a%2Fb", "/a/b", True),
    ("Disallow: /ü", "/%C3%BC", False),
    ("disallow : /x # not this", "/x/y", False),
    ("Disallow: /fish*", "/fishing", False),
    ("Disallow: /fish", "/Fish", True),
    ("Disallow: /*a*b$", "/xaab", False),
    ("Disallow: /*ab*b$", "/xab", True),
    ("Disallow: /*", "/", False),
    ("Disallow: /" + "*a" * 40 + "$", "/" + "a" * 5000 + "b", True),
])
def test_rules(rules, path, allowed):
    assert Robots(f"User-agent: *\n{rules}\n", "PageLamp").allows("https://a.test" + path) is allowed


def test_groups():
    text = ("\ufeffUser-agent: Other\nUser-agent: PageLamp/1.0\nDisallow: /both\n\nUser-agent: *\nDisallow: /\n\n"
            "Sitemap: https://a.test/s.xml\n\nUser-agent: pagelamp\nDisallow: /more\n")
    ours, other, any_ = Robots(text, "PageLamp"), Robots(text, "Other"), Robots(text, "Third")
    assert [ours.allows("https://a.test" + p) for p in ("/", "/both", "/more", "/robots.txt")] == [True, False, False, True]
    assert other.allows("https://a.test/more") and not other.allows("https://a.test/both")
    assert not any_.allows("https://a.test/") and any_.allows("https://a.test/robots.txt")
    assert Robots("<html>not a robots file</html>", "PageLamp").allows("https://a.test/x")
