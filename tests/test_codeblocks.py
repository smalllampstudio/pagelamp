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
