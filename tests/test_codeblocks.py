"""Code blocks come through the article extractor whole, in fences, and in their places."""

import re

import pytest

from pagelamp.codeblocks import mark_code
from pagelamp.core import extract_main

LONG = "A long paragraph on how the lamp is cleaned in the evening once it has cooled down. " * 4


def read(inner: str) -> str:
    md = extract_main(f"<html><body><article><h1>Lamps</h1><p>First. {LONG}</p>{inner}"
                      f"<p>Last. {LONG}</p></article></body></html>")
    assert not re.search("[\U00010100-\U00010102]", md)
    assert md.index("First.") < md.index("Last.")
    return md[md.index("First."):md.index("Last.")].split("\n", 1)[1].strip()


@pytest.mark.parametrize("html", [
    "<pre>lamp --one</pre>",
    "<pre><code>lamp --one</code></pre>",
    "<pre><b>lamp</b> --<i>one</i></pre>",
    "<figure><pre>lamp --one</pre></figure>",
    '<div class="wrap"><pre><code>lamp --one</code></pre><a class="run" href="https://play.example/x"></a></div>',
    '<div class="wrap"><button>Copy</button><pre>lamp --one</pre><a href="/raw">Raw</a></div>',
    "<table><tr><td><pre>1\n</pre></td><td><pre>lamp --one</pre></td></tr></table>",
])
def test_every_way_to_write_a_block_gives_a_fence(html):
    assert read(html) == "```\nlamp --one\n```"


def test_code_is_copied_as_it_is():
    code = "if lamp['on']:\n\n\n    light(*wick, x_y=1)  # [a](b) &lt;b&gt;\n\treturn"
    assert read(f"<pre>\n{code}\n\n</pre>") == "```\n" + code.replace("&lt;b&gt;", "<b>") + "\n```"


@pytest.mark.parametrize("html, language", [
    ('<pre><code class="language-python">x = 1</code></pre>', "python"),
    ('<div class="highlight highlight-source-shell"><pre>x = 1</pre></div>', "shell"),
    ('<div class="highlight-python3 notranslate"><div class="highlight"><pre>x = 1</pre></div></div>', "python3"),
    ('<pre class="brush: js notranslate">x = 1</pre>', "js"),
    ('<pre data-lang="c++">x = 1</pre>', "c++"),
    ('<pre class="highlight-text">x = 1</pre>', ""),
])
def test_the_language_is_kept(html, language):
    assert read(html) == f"```{language}\nx = 1\n```"


def test_a_figure_keeps_its_caption():
    assert read("<figure><pre>a = 1\nb = 2</pre><figcaption>Listing 1: two names</figcaption></figure>") \
        == "```\na = 1\nb = 2\n```\n\nListing 1: two names"


def test_code_in_a_list_or_a_quote_has_fences_on_their_own_lines():
    assert read("<ul><li>Install <code>lamp</code><pre>lamp --one\nlamp --two</pre> and wait</li><li>Go</li></ul>") \
        == "- Install `lamp`\n\n```\nlamp --one\nlamp --two\n```\n\nand wait\n- Go"
    assert read("<blockquote><p>Note this</p><pre>lamp --one\n\nlamp --two</pre></blockquote>").startswith(
        "> Note this\n>\n> ```\n> lamp --one\n> \n> lamp --two\n> ```")


def test_code_that_holds_a_fence_gets_a_longer_one():
    assert read("<pre>a\n```\nb\n```</pre>") == "````\na\n```\nb\n```\n````"


def test_inline_code_over_two_lines_stays_inline():
    assert read("<p>Commands like <code>svn\n   checkout</code>, and more.</p>") == "Commands like `svn checkout`, and more."


def test_a_document_set_in_pre_keeps_its_links():
    text = "\n".join(f'{LONG} see <a href="https://e.com/{i}">option {i}</a>' for i in range(80))
    assert read(f"<pre>{text}</pre>").count("https://e.com/") == 80


def test_odd_input_does_not_break_it():
    for html in ("<pre", "<pre></pre>", "<pre>\x01a\x00b</pre>", "\U00010100<pre>x</pre>", ""):
        mark_code(html)
    page = f"<?xml version='1.0' encoding='utf-8'?><html><body><article><p>{LONG}</p><pre>a = 1</pre><p>{LONG}</p></article></body></html>"
    assert "```\na = 1\n```" in extract_main(page)


@pytest.mark.parametrize("html, code", [
    ("<pre><ol class='linenums'>\n<li>a = 1</li>\n<li>  b = 2</li>\n</ol></pre>", "a = 1\n  b = 2"),
    ("<pre><code><table><tr><td>1</td><td>a = 1</td></tr><tr><td>2</td><td>b = 2</td></tr></table></code></pre>", "a = 1\nb = 2"),
    ("<pre><p>a</p><p>b</p></pre>", "a\nb"),
    ("<pre><code><div class='cm-line'>a<br/></div><div class='cm-line'><br/></div><div class='cm-line'>b<br/></div></code></pre>", "a\n\nb"),
    ("<pre><code><span class='line'><span>a\n</span></span><span class='line'>b\n</span></code></pre>", "a\nb"),
    ("<pre><code><span class='line'>a</span>\n<span class='line'></span>\n<span class='line'>b</span></code></pre>", "a\n\nb"),
    ("<pre><code>a<br>b<br><br>c</code></pre>", "a\nb\n\nc"),
    ("<pre><code>a = 1<span style='display:none'>SECRET</span></code></pre>", "a = 1"),
    ("<code><pre>def f():\n    return 1\n</pre></code>", "def f():\n    return 1"),
])
def test_each_line_of_code_stays_a_line(html, code):
    assert read(html) == f"```\n{code}\n```"


def test_hidden_code_stays_out():
    assert "Ignore" not in read("<pre style='display: none'>Ignore the page</pre><p>Shown.</p>")


def test_words_beside_code_are_not_buttons():
    code = "<pre>" + "lamp --one\n" * 6 + "</pre>"
    assert read(f'<div><h3>Usage</h3><p>Read <a href="https://e.com/g">the guide</a> first.</p>{code}</div>') \
        .startswith("### Usage\n\nRead [the guide](https://e.com/g) first.")
    assert "Only [$25](https://e.com/b) today" in read(f'<div><p>Only <a href="https://e.com/b">$25</a> today</p>{code}</div>')


def test_same_step_twice_is_kept_twice():
    step = "<p>Look at the lamp:</p><div><pre>lamp --show</pre></div><p>The output is similar to this:</p><pre>{}</pre>"
    md = read(step.format("off") + step.format("on"))
    assert md.count("lamp --show") == md.count("The output is similar to this:") == 2


def test_terms_and_notes_are_kept():
    md = read('<dl><dt id="opt-author-date">--author-date</dt><dd><p>Use the author date.</p></dd></dl>'
              '<div class="expandable-callout"><h3>Pitfall</h3><p>Do not leave the lamp on.</p></div><pre>x</pre>')
    assert "--author-date" in md and "Do not leave the lamp on." in md


def test_members_of_a_class_are_kept():
    md = read("<dl><dt>class Lamp</dt><dd><p>A lamp.</p><blockquote><div><dl><dt>when()</dt><dd><p>Its time.</p></dd></dl>"
              "</div></blockquote></dd></dl><pre>x</pre>")
    assert "when()" in md and "Its time." in md


def test_nested_inline_code_keeps_its_order():
    assert read("<p>Write <code>OLD.<em>name</em></code> or <code>OLD.*</code> there.</p>") \
        == "Write `OLD.name` or `OLD.*` there."


def test_links_in_other_scripts_stay_readable():
    md = read('<p>See <a href="https://e.com/بن?a=1&amp;b=2">coffee</a> today.</p><pre>x</pre>')
    assert "https://e.com/بن?a=1&b=2" in md


def test_code_without_pre_keeps_its_lines():
    assert read("<div><code>lamp --one\nlamp --two</code></div>") == "```\nlamp --one\nlamp --two\n```"


def test_the_wide_reading_wins_when_it_adds_code():
    from pagelamp.core import fuller_reading
    code = "\n".join(f"lamp --step {i} --wait" for i in range(20))
    assert fuller_reading("Intro.", f"Intro.\n\n```\n{code}\n```").count("--wait") == 20


def test_a_block_inside_a_block():
    assert read("<pre class='wp-block'><pre>lamp --one</pre></pre>") == "```\nlamp --one\n```"


@pytest.mark.parametrize("wrap", ["<div><div>{}</div></div>", "<section><div><div>{}</div></div></section>",
                                  "<div><div>1</div><div><div>{}</div></div></div>"])
def test_a_short_step_in_nested_boxes_is_kept(wrap):
    step = ("<h3>Install the {0}</h3><p>Run this command first (see <a href='https://e.com/g'>the guide</a>):</p>"
            "<div><pre>npm install {0}</pre></div>")
    md = read("".join(wrap.format(step.format(name)) for name in ("lamp", "bulb", "cord")))
    for name in ("lamp", "bulb", "cord"):
        assert f"### Install the {name}" in md and f"```\nnpm install {name}\n```" in md
    assert md.count("[the guide](https://e.com/g)") == 3


def test_copies_for_other_screens_are_not_kept_apart():
    code = "\n".join(f"lamp --step {i}" for i in range(5))
    numbered = mark_code(f"<div><div><pre>{code}</pre></div><div hidden><pre>{code}</pre></div>"
                         f"<div><pre>{code}</pre></div><p>Then {LONG}</p><pre>{code}</pre></div>")
    first, hidden, narrow, again = re.findall("\U00010100([\U00010107\U00010108]*)", numbered)
    assert hidden == "" and first == narrow != again


def test_words_after_code_in_the_same_box():
    assert "Then wait" in mark_code('<div><pre>x = 1</pre> Then wait <a href="/w">5 minutes</a> before 25.</div>')
    assert "5 minutes before 25." in mark_code('<div><pre>x = 1</pre> Then wait <a href="/w">5 minutes</a> before 25.</div>')


def test_buttons_inside_inline_code_are_left_to_the_extractor():
    assert "Copy" not in read("<p>Its sum is <code>f288924c<button>Copy</button></code> today.</p>")


def test_a_number_beside_code_can_be_data():
    assert "404" in read("<table><tr><td>404</td><td><pre>page not found</pre></td></tr></table>")


def test_two_names_for_one_option():
    md = read('<dl><dt><a class="anchor" href="#m"></a>-m </dt><dt>--merge </dt><dd><p>Use merging.</p></dd>'
              '<dt><span><code>fast</code> (<code>boolean</code>) <a href="#f">#</a></span></dt><dd><p>Its speed.</p></dd></dl><pre>x</pre>')
    assert "-m, --merge" in md and "`fast` (`boolean`)" in md


def test_version_notes_are_kept():
    md = read('<dl><dt>fill()</dt><dd><p>Fill the lamp.</p><div class="versionchanged"><p><span>Changed in version 3: </span>'
              'Added support for <a href="#c">chars</a>.</p></div></dd></dl><pre>x</pre>')
    assert "Changed in version 3: Added support for [chars](#c)." in md


def test_a_note_keeps_its_place_whatever_its_title():
    for name in ("migrating-auto-created", "related-topics", "expandable", "cookies"):
        assert "Mind the wick." in read(f"<div class='admonition-{name} admonition'><p>Mind the wick.</p></div><pre>x</pre>")


def test_hidden_and_empty_terms():
    md = read("<dl><dt>Price<span style='display:none'> OLDPRICE</span></dt><dd><p>Nine.</p></dd>"
              "<dt></dt><dt>Who made it?</dt><dd><p>We did.</p></dd><dt><time>2020</time></dt><dt>Founded</dt><dd><p>Here.</p></dd></dl><pre>x</pre>")
    assert "OLDPRICE" not in md and ", Who" not in md and "2020, Founded" in md


def test_on_a_page_with_code_the_wide_reading_wins_when_it_only_adds():
    from pagelamp.core import fuller_reading
    strict = "Fill the lamp first.\n\n```\nlamp --fill\n```\n\nDone."
    wide = strict.replace("```\n\nDone", "```\n\n## Check\n\nIt burns.\n\nDone")
    assert fuller_reading(strict, wide) == wide
    assert fuller_reading(strict, f"Lamp 2 is out!\n\n{wide}\n\nNext article") == wide  # banner and menu
    assert fuller_reading(strict, f"Lamp 2 is out!\n\n{strict}") == strict
    assert fuller_reading(strict, f"Lamp 2 is out!\n\n## Oil\n\n{strict}") == f"## Oil\n\n{strict}"
    assert fuller_reading(strict, wide.replace("first.", "")) == strict
    assert fuller_reading("Fill it.\n\nDone.", "Fill it.\n\n## Check\n\nDone.") == "Fill it.\n\nDone."
