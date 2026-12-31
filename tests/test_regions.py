"""Which parts of a page are content, and how they are written."""
import time

import pytest

from pagelamp.core import read_page

P = "<p>This guide explains one step of the setup in enough words to count as real content, and it says so twice.</p>"
TEXT = P[3:-4]


def read(body, head=""):
    html = f"<html><head><title>T</title>{head}</head><body><main><h1>Service</h1>{P * 3}{body}</main></body></html>"
    text = read_page(html, "https://x.test/s").markdown
    return text.replace("\n\n".join([TEXT] * 3), "").removeprefix("# Service").strip().replace(TEXT, "TEXT")


def test_a_place_that_was_not_closed():
    text = read(f"<h2>One<a id='one'></h2>{P}<a name='two'><h2>Two</h2>{P}<ul><li>x</li></ul><a id=three><h3>Three</h3>{P}")
    assert text == "## One\n\nTEXT\n\n## Two\n\nTEXT\n\n- x\n\n### Three\n\nTEXT"


def test_what_stands_under_a_page_stays_out():
    text = read(f"<h2>End</h2>{P}<div id='feedback'><h2>Feedback</h2><p>Was this page helpful?</p><button>Yes</button></div>"
                "<div class='after'><a href='/prev'>Previous: Pods</a><a href='/next'>Next: Ingress</a></div>")
    assert text == "## End\n\nTEXT"


SHOP = "".join(f"<li><h3><a href='/p{n}'>Kettle {n}</a></h3><p>${n}9.00</p></li>" for n in range(1, 7))


@pytest.mark.parametrize("title, stays", [
    ("Popular products", True), ("Popular items", True), ("Best kettles", True), ("Others like you also bought", False),
    ("Customers frequently viewed", False), ("Customers who bought this also bought", False)])
def test_a_list_of_things_is_other_things_only_under_such_a_title(title, stays):
    page = f"<html><body><main><h1>Shop</h1>{P}<h2>Hours</h2>{P}<section><h2>{title}</h2><ul>{SHOP}</ul></section></main></body></html>"
    assert ("Kettle 3" in read_page(page, "https://x.test/" + ("menu" if stays else "s")).markdown) == stays


@pytest.mark.parametrize("title", ["What customers should know before they buy", "Customers often buy the wrong size", "People also viewed it as art"])
def test_advice_about_customers_is_text(title):
    assert "TEXT" in read(f"<section><h2>{title}</h2>{P}{P}</section>").split(title)[-1]


def test_a_link_to_the_next_step_is_text():
    assert read("<p><a href='/a'>Next steps</a></p>") == "[Next steps](https://x.test/a)"


def test_links_stay_apart():
    assert read("<div><a href='/a'>One</a><a href='/b'>Two</a> text</div>") == "[One](https://x.test/a) [Two](https://x.test/b) text"


def test_brackets_of_a_type_stay_at_its_name():
    assert read("<p><a href='/t'>type</a><em>[T]</em> run()<a href='/s'>[source]</a></p>") == "[type](https://x.test/t)*[T]* run()[[source]](https://x.test/s)"


def test_signs_of_an_icon_font():
    assert read(f"<h2>Use<a class='headerlink' href='#use'>\uf0c1</a></h2>{P}<p>\uf015 Home <a href='/x'>\uf09b</a></p>") == "## Use\n\nTEXT\n\nHome"


def test_a_picture_in_an_address_is_not_written():
    assert read(f"<p>Look <img src='data:image/svg+xml;base64,AAAA'> here <a href='data:image/png;base64,{'A' * 500}'>icon</a></p>") == "Look here icon"


@pytest.mark.parametrize("link", ["#tool", "/s#tool", "https://x.test/s#tool"])
def test_a_title_that_links_to_itself(link):
    assert read(f"<h2 id='tool'><a href='{link}'>Install the tool</a></h2>{P}") == "## Install the tool\n\nTEXT"


def test_text_that_nobody_sees_is_left_out():
    assert read(f"<h2>End</h2>{P}<div style='display:none'>Old text</div><p hidden>Older text</p>") == "## End\n\nTEXT"


def test_titles_of_tables():
    text = read("<table><caption>Sizes</caption><tr><td>a</td><td><table><caption>Inner</caption><tr><td>1</td><td>2</td></tr>"
                "<tr><td>3</td><td>4</td></tr></table></td></tr><tr><td>b</td><td>c</td></tr></table>")
    assert text == "Sizes\n\n| a | Inner<br>1 · 2<br>3 · 4 |\n| --- | --- |\n| b | c |"


@pytest.mark.parametrize("tabs", [
    "<div role='tablist'><button role='tab' aria-controls='a'>npm</button><button role='tab' aria-controls='b'>yarn</button></div>"
    "<div id='a' role='tabpanel'>{0}</div><div id='b' role='tabpanel' hidden>{1}</div>",
    "<ul role='tablist'><li role='tab'>npm</li><li role='tab'>yarn</li></ul>"
    "<div role='tabpanel'>{0}</div><div role='tabpanel' hidden>{1}</div>",
    "<ul><li><a role='tab' href='#a'>npm</a></li><li><a role='tab' href='#b'>yarn</a></li></ul>"
    "<div id='a'>{0}</div><div id='b' style='display:none'>{1}</div>",
    "<div class='vp-code-group'><div class='tabs'><input type='radio'><label>npm</label><input type='radio'><label>yarn</label></div>"
    "<div class='blocks'><div class='language-sh active'><span class='lang'>sh</span>{0}</div>"
    "<div class='language-sh'><span class='lang'>sh</span>{1}</div></div></div>",
])
def test_the_name_of_a_tab_stands_above_its_text(tabs):
    code = ["<pre><code class='language-sh'>npm i lamp</code></pre>", "<pre><code class='language-sh'>yarn add lamp</code></pre>"]
    assert read(tabs.format(*code)) == "**npm**\n\n```sh\nnpm i lamp\n```\n\n**yarn**\n\n```sh\nyarn add lamp\n```"


def test_formulas_drawn_by_mathjax():
    math = "<mjx-container><svg></svg><mjx-assistive-mml><math><mi>a</mi><mo>≠</mo><mn>0</mn></math></mjx-assistive-mml></mjx-container>"
    assert read(f"<p>When {math}, two.</p>") == "When $a ≠ 0$, two."


def test_sentences_in_a_chart():
    assert read("<p>Before</p><svg><text>Revenue grew twelve percent</text><text>10</text><text>May</text></svg> after") == \
        "Before\n\nafter\n\nRevenue grew twelve percent"


@pytest.mark.parametrize("body", [
    "<ul>" + "<li class=a style='display:none'>one</li>" * 20000 + "</ul>",
    "<div aria-hidden=true>$5</div>" * 5000,
    "<div class='related'><p>word word</p>" * 200,
    "<table><tr><td>a<td>" * 150,
    "<div>" + "".join(f"<a href='/x{i}'>link {i}</a> " for i in range(20000)) + "</div>",
    "<div role='tablist'><button role='tab'>a</button>" * 200,
    "<p>" + "(" * 100000 + "$" * 100000 + "</p>",
    "<b>" * 2000 + "x",
], ids=["hidden items", "covered prices", "parts in parts", "tables in tables", "links", "tabs", "signs", "deep"])
def test_a_page_made_to_be_slow(body):
    start = time.perf_counter()
    read(body)
    assert time.perf_counter() - start < 5  # it takes less than one second
