"""Pages that were read wrongly without a word: lost paragraphs, steps outside the article, menus from a CDN, other pages."""
import json
import time

import httpx
import pytest

from pagelamp import core, gaps
from test_docs_sites import HOST, SENTENCE, Host, reader  # noqa: F401  (reader is a fixture)

A, B, C = (f"Paragraph {name} tells the reader something new about the {thing}, in more than one short clause, and then ends."
           for name, thing in (("one", "history of the lamp"), ("two", "glass around the flame"), ("three", "oil that it burns")))


def to_page(body, head="", url="https://example.test/a/story", article=True):
    tag = "article" if article else "div"
    html = f"<html><head><title>T</title>{head}</head><body><{tag}><h1>The story of the lamp</h1>{body}</{tag}></body></html>"
    return core.Reader._to_page(html, url, "http", core.Want(), status=200)


def prepared(body):
    html, _, _ = core._prepare_html(f"<html><head><title>T</title></head><body><article><h1>The story of the lamp</h1>{body}</article></body></html>", False)
    return core.Reader._to_page(html, "https://example.test/a/story", "http", core.Want(), status=200).markdown


def ld(data):
    return f"<script type='application/ld+json'>{json.dumps(data)}</script>"


# ---------------------------------------------------------------- lost paragraphs

def test_a_paragraph_between_two_others_goes_back():
    assert gaps.put_back(f"{A}\n\n{C}", f"# Title\n\n{A}\n\n{B}\n\n{C}\n\n{SENTENCE}") == f"{A}\n\n{B}\n\n{C}"


@pytest.mark.parametrize("between", [
    "Read more", "## A heading that is long enough to look like a paragraph, but it is a heading and stays where it was found",
    f"[{B}](https://example.test/other)", "\n".join(["- Credit: The Lamp Magazine, all rights reserved"] * 4),
    "| " + B + " | 1 |", "<iframe src='https://example.test/player' width='100%'></iframe> " + B,
    "You disabled JavaScript. " + B])
def test_what_is_no_paragraph_stays_out(between):
    assert gaps.put_back(f"{A}\n\n{C}", f"{A}\n\n{between}\n\n{C}") == f"{A}\n\n{C}"


def test_text_beyond_the_ends_stays_out():
    assert gaps.put_back(f"{A}\n\n{B}", f"{C}\n\n{A}\n\n{B}\n\n{SENTENCE * 2}") == f"{A}\n\n{B}"


def test_only_the_new_lines_of_a_list_are_added():
    old = "- The default of the first setting is to delete the journal"
    new = "- The normal behaviour is written down in the manual, see the chapter about journals, and in the source code of the program."
    assert gaps.put_back(f"{A}\n\n{old}\n\n{C}", f"{A}\n\n{old}\n{new}\n\n{C}").count("The default of the first") == 1


def test_a_code_block_goes_back_whole():
    code = "```\nimport lamp\n\n\ndef light(flame, oil, glass):\n    return lamp.burn(flame, oil, glass, minutes=30, bright=True, colour=\"warm\")\n```"
    assert code in gaps.put_back(f"{A}\n\n{C}", f"{A}\n\n{code}\n\n{C}")


def test_a_boxed_remark_in_an_article():
    page = to_page(f"<p>{A}</p><p>{SENTENCE * 3}</p><figure class='boxed'><p>{B}</p></figure><p>{C}</p><p>{SENTENCE * 2}</p>")
    assert page.markdown.count(B) == 1 and page.markdown.index(A) < page.markdown.index(B) < page.markdown.index(C)


def test_an_article_in_several_boxes_is_read_to_its_end(monkeypatch):
    def box(name, *texts):
        return f"<div class='outer'><div class='chapter'><h2>{name}</h2>{''.join(f'<p>{t}</p>' for t in texts)}</div></div>"

    first = f"## The first lamps\n\n{A}\n\n{SENTENCE * 5}"
    read = core.extract_main

    def only_the_first_box(*args, **kwargs):  # as the article reader does on some sites
        out = read(*args, **kwargs)
        return (first, *out[1:]) if isinstance(out, tuple) else first

    monkeypatch.setattr(core, "extract_main", only_the_first_box)
    others = "<div class='bio'><div class='person'><p>The author has written about lamps for many years and lives near the sea with two cats.</p></div></div>"
    text = to_page(box("The first lamps", A, SENTENCE * 5) + box("The glass", B, B.replace("two", "two again")) + box("The oil", C) + others,
                   article=False, head=ld({"@type": "Article", "headline": "The story of the lamp"})).markdown
    assert [text.count(p) for p in (A, B, C)] == [1, 1, 1] and "two cats" not in text
    assert text.index("## The glass") < text.index(B) < text.index("## The oil") < text.index(C)


def test_the_rest_goes_after_what_stands_before_it():
    import lxml.html
    doc = lxml.html.fromstring("<main>" + "".join(f"<div class=x><p>{t}</p></div>" for t in (A, B, C)) + f"<div class=y><p>{SENTENCE * 2}</p></div></main>")
    reading = f"# Lamp\n\n{A}\n\n## Glass\n\n{B}\n\n- a list\n\nA short line\n\n{C}\n\n{SENTENCE * 2}"
    assert gaps.put_rest(A, reading, doc) == f"{A}\n\n## Glass\n\n{B}\n\n- a list\n\n{C}"
    assert gaps.put_rest(SENTENCE * 2, reading, doc) == SENTENCE * 2  # it stands in another kind of box
    assert gaps.put_rest(reading, reading, doc) == reading


def test_tags_in_the_text_are_no_letters():
    assert gaps.letters("a <u>B</u>[c<sup>2</sup>](https://x.test) 1 < 2") == "abc212"


# ------------------------------------------------- what the page says it holds

STEPS = ["Peel the potatoes and cut them into thin slices.", "Fry them slowly in olive oil for twenty minutes.",
         "Beat the eggs and mix everything in a large bowl.", "Cook the omelette on both sides until it is golden."]
RECIPE = {"@type": "Recipe", "recipeIngredient": ["3 potatoes of medium size", "6 fresh eggs from the farm"],
          "recipeInstructions": [{"@type": "HowToStep", "text": step} for step in STEPS]}


def test_the_steps_of_a_recipe_come_with_their_heading():
    reading = f"# Omelette\n\n{A}\n\n{B}\n\n### Preparation\n\n" + "\n".join(f"{n}. {s}" for n, s in enumerate(STEPS, 1)) + f"\n\n{C}"
    text = gaps.put_stated(f"{A}\n\n{B}", reading, gaps.stated([RECIPE]))
    assert text.startswith(f"{A}\n\n{B}\n\n### Preparation\n\n1. Peel the potatoes") and text.endswith("golden.")


def test_nothing_is_added_when_the_steps_are_there_or_nowhere():
    full = A + "\n\n" + "\n".join(f"- {s}" for s in ["3 potatoes of medium size", "6 fresh eggs from the farm", *STEPS])
    assert gaps.put_stated(full, full + "\n\n" + B, gaps.stated([RECIPE])) == full
    assert gaps.put_stated(A, f"{A}\n\n{B}", gaps.stated([RECIPE])) == A


def test_stated_pieces():
    sections = {"recipeInstructions": [{"@type": "HowToSection", "itemListElement": [{"text": STEPS[0]}, {"text": STEPS[1]}]}, STEPS[2]]}
    answer = {"@type": "Question", "name": "Why?", "acceptedAnswer": {"text": "<p>Because the glass keeps the wind out &amp; the light in.</p>"}}
    assert gaps.stated([sections, answer, {"step": "short"}]) == [
        *(gaps.letters(s) for s in STEPS[:3]), "becausetheglasskeepsthewindoutthelightin"]


def test_the_page_of_a_video_has_its_description():
    said = "The mayor was booed several times on Sunday while speaking about the new street lamps of the old town, a report says."
    others = "".join(f"<li><a href='/v/{n}'><h2>Another video about something else, number {n}</h2></a> 01:0{n}</li>" for n in range(8))
    page = to_page(f"<div class='player'><p>{said}</p></div><ul>{others}</ul>", ld({"@type": "VideoObject", "description": said}))
    assert said in page.markdown


# ----------------------------------------------------------- pages that scripts write

def test_text_in_the_data_of_scripts():
    prose = [f"This lamp, number {n}, burns for a long time and gives a warm light that most of our testers liked very much indeed." for n in range(9)]
    data = json.dumps({"picks": [{"description": f"<p>{p}</p>"} for p in prose]})
    menu = "[Lamps](https://example.test/lamps) [Oil](https://example.test/oil) " * 40
    assert gaps.told_by_scripts(f"<script id='data' type='application/json'>{data}</script>", menu)
    assert gaps.told_by_scripts("<div data-props=\"" + data.replace("&", "&amp;").replace('"', "&quot;") + "\"></div>", menu)
    assert not gaps.told_by_scripts(f"<script type='application/ld+json'>{data}</script>", menu)
    assert not gaps.told_by_scripts(f"<script>{data}</script>", "\n\n".join((A, B, C, SENTENCE * 2)))
    assert not gaps.told_by_scripts(f"<script>{data}</script>", "\n".join(f"| {n} | Team {n} |" for n in range(20)))


async def test_the_browser_reads_them(reader, monkeypatch):
    data = json.dumps([f"The lamp with the number {n} burns for a long time and gives a warm light that all of our many testers liked very much indeed." for n in range(9)])
    html = f"<html><head><title>Best lamps</title></head><body><h1>Best lamps</h1><p>{'Log in to see all of it. ' * 12}</p><script>var d={data}</script></body></html>"
    reader.serve(Host({"/best": html}))
    seen = []

    async def browser(url, want, timeout):
        seen.append(url)
        return core.Page(url=url, ok=len(seen) == 1, markdown=SENTENCE * 20, chars=len(SENTENCE) * 20, mode="browser", status=200, error="it broke")
    monkeypatch.setattr(reader, "_fetch_browser", browser)
    assert (await reader.read(HOST + "/best")).mode == "browser"
    again = await reader.read(HOST + "/best", fresh=True)
    assert again.mode == "http" and "scripts write most of this page" in again.note and len(seen) == 2


# ------------------------------------------------------------------ Markdown from the CDN

def by_cdn(front="title: Lamps\ndescription: All about lamps"):
    return f"---\n{front}\n---\n\nSkip to content\n\n- Menu one\n- Menu two\n\n# Lamps\n\n{SENTENCE * 6}\n\n```json\n{{\"@context\":\"https://schema.org\"}}\n```"


async def test_the_html_is_read_when_the_cdn_made_the_markdown(reader):
    html = f"<html><head><title>Lamps</title></head><body><nav><a href='/1'>Menu one</a></nav><main><h1>Lamps</h1><p>{SENTENCE * 6}</p></main></body></html>"
    host = reader.serve(Host({"/a": html, "/b": html}, {"/a": by_cdn(), "/b": by_cdn()}, {"server": "cloudflare"}))
    page = await reader.read(HOST + "/a", mode="http")
    assert page.mode == "http" and "Menu one" not in page.markdown and "schema.org" not in page.markdown
    await reader.read(HOST + "/b", mode="http")
    assert host.asked == [("/a", "markdown"), ("/a", "html"), ("/b", "html")]


async def test_the_markdown_stays_when_there_is_no_html(reader):
    reader.serve(Host({}, {"/a": by_cdn()}, {"server": "cloudflare"}))
    page = await reader.read(HOST + "/a", mode="http")
    assert page.ok and page.mode == "markdown"


@pytest.mark.parametrize("front, server", [("title: Lamps\ncanonical: https://x.test", "cloudflare"), ("title: Lamps", "nginx")])
def test_markdown_by_the_site_is_kept(front, server):
    assert not core.converted_by_cdn(httpx.Headers({"server": server}), by_cdn(front))
    assert core.converted_by_cdn(httpx.Headers({"server": "cloudflare"}), by_cdn())


# ---------------------------------------------------------------------- another page

@pytest.mark.parametrize("asked, final, says", [
    ("https://a.test/index.php/news/press-releases/4086-report", "https://www.a.test/news/", "a page above"),
    ("https://a.test/blog/a-long-title", "https://a.test/", "a page above"),
    ("https://a.test/account/orders", "https://a.test/login?next=/account/orders", "sign-in page"),
    ("https://a.test/blog/eight-principles-of-great-design", "https://a.test/docs/clients/js", "something else"),
    ("https://a.test/passportfeesandprocessingtimes.aspx", "https://a.test/Pages/ApplyRenew.aspx", "something else"),
    ("https://a.test/blog/a-long-title", "https://b.test/2026/a-long-title/", ""),
    ("https://a.test/home", "https://a.test/", ""), ("https://a.test/en", "https://a.test/", ""),
    ("https://a.test/index.html", "https://a.test/", ""), ("https://a.test/", "https://a.test/en/", ""),
    ("https://a.test/t/8f3kd92jd03kd92kd9", "https://b.test/story/lamps", ""),
    ("https://a.test/articles/lamp_oil", "https://a.test/articles/lamp-oil/", ""),
    ("https://a.test/search/lamps", "https://a.test/?q=lamps", "")])
def test_where_an_address_leads(asked, final, says):
    note = core.led_elsewhere(asked, final)
    assert says in note and bool(says) == bool(note)


def test_part_of_a_page_for_subscribers():
    paid = ld({"@type": "NewsArticle", "isAccessibleForFree": False})
    assert "for subscribers" in to_page(f"<p>{A}</p><p>{SENTENCE * 4}</p>", paid).note
    assert not to_page(f"<p>{A}</p><p>{SENTENCE * 4}</p>", paid.replace("false", "true")).note


def test_a_question_whether_the_reader_is_human():
    assert core.looks_like_challenge("# Client Challenge\n\nA required part of this site couldn’t load. This may be due to a browser extension.", 200)


def test_a_link_around_the_lines_of_a_cell():
    row = "<tr><td><a href='/t'><div>Arsenal</div><div></div></a></td><td><div>38</div></td></tr>"
    page = to_page(f"<p>{SENTENCE * 4}</p><table><tr><th>Team</th><th>Points</th></tr>{row * 5}</table>", article=False)
    assert "| [Arsenal](https://example.test/t) | 38 |" in page.markdown


# ------------------------------------------------- pages that are none, or stop early

@pytest.mark.parametrize("sentence", [
    "This article is for subscribers only. Please log in.", "This post is for paid members only", "Subscribe now to keep reading this story.",
    "To read the rest of this story subscribe to Lamp+.", "Log in or create an account to unlock this post.",
    "Dieser Artikel ist nur für Abonnenten lesbar.", "Cet article est réservé aux abonnés.", "Contenido exclusivo para suscriptores registrados"])
def test_the_page_says_that_it_stops_early(sentence):
    page = to_page(f"<p>{A}</p><p>{B}</p><div class='gate'><p>{sentence}</p></div>")
    assert page.ok and "may stop early" in page.note


@pytest.mark.parametrize("body", [
    "<div class='subscription-modal'><p>Subscribe now to keep reading and get access to the full archive.</p></div>",
    "<p>Make sure to read the entire post before you write to the author of it.</p>", "<p>Sign up to the newsletter to read more about lamps.</p>",
    "<div class='comments'><p>Why do I have to subscribe to keep reading this?</p></div>"])
def test_other_words_about_subscribers_are_no_wall(body):
    assert not to_page(f"<p>{A}</p><p>{B}</p>{body}").note


@pytest.mark.parametrize("title, gone", [
    ("Resource Not Found - Lamps", True), ("404", True), ("404 - Lamps", True), ("Page not found | Lamps", True), ("Seite nicht gefunden", True),
    ("Page introuvable", True), ("How to make a good 404 page", False), ("404 ways to light a room", False), ("Peugeot 404: a history", False),
    ("The lamp was found", False), ("Treasure not found: the long search for the lamp of the king of the sea and of his three sons", False)])
def test_a_title_that_says_there_is_no_page(title, gone):
    assert gaps.says_gone(title) is gone


def test_a_page_that_calls_itself_not_found_has_a_note():
    html = f"<html><head><title>Page not found | Lamps</title></head><body><main><p>{A}</p><p>{B}</p></main></body></html>"
    assert "may be gone" in core.Reader._to_page(html, "https://example.test/x", "http", core.Want(), status=200).note


def test_an_address_that_expired():
    assert "may be gone" in core.led_elsewhere("https://cars.test/sale/758094211", "https://cars.test/sale/all?redirectExpiredPage=1&zip=1")
    assert not core.led_elsewhere("https://cars.test/sale/758094211", "https://cars.test/sale/758094211-red-car?zip=1")


@pytest.mark.parametrize("words", ["Making sure you're not a bot!", "Verifying that you are not a bot", "Please confirm you’re not a robot"])
def test_a_check_for_humans_is_no_page(words):
    assert core.looks_like_challenge(f"# {words}\n\nLoading...", 200)


def test_a_check_for_humans_that_explains_itself():
    assert core.looks_like_challenge(f"# Making sure you're not a bot!\n\n{SENTENCE * 20}", 200)
    assert not core.looks_like_challenge(f"# Lamps\n\n{SENTENCE * 20}\n\nWe are making sure you're not a bot with this form.", 200)


async def test_a_check_in_another_language(reader):
    page = await reader._read_html("<html><head><title>Einen Moment</title></head><body><p>Wir sehen kurz nach.</p>"
                                   "<script id=\"anubis_challenge\" type=\"application/json\">{}</script></body></html>", "https://example.test/", "http", core.Want(), 200)
    assert not page.ok and page.error == core.HUMAN_CHECK


async def test_an_empty_page_that_leads_to_a_check(reader):
    html = '<html><head><meta http-equiv="refresh" content="0;/.well-known/sgcaptcha/?r=%2Fx"></head></html>'
    assert (await reader._read_html(html, "https://example.test/", "http", core.Want(), 200)).error == core.HUMAN_CHECK


def test_a_heading_over_nothing_gets_its_part_back():
    other = f"# Soup\n\n{A}\n\n## You need\n\n- 2 onions\n- 1 potato\n\n## What to do\n\n{B}\n\n## More soups\n\n- [Tomato](/t)"
    assert gaps.fill_sections(f"# Soup\n\n{A}\n\n## You need\n\n## What to do\n\n{B}\n\n## More soups", other) == other[:other.index("\n\n- [Tomato]")]
    held = f"# Soup\n\n{A}\n\n## You need\n\n### Tools\n\n{B}"  # a heading over another one is not empty
    assert gaps.fill_sections(held, other) == held
    twice = f"{other}\n\n## You need\n\n- a pot"
    empty = f"{A}\n\n## You need\n\n## What to do\n\n{B}"
    assert gaps.fill_sections(empty, twice) == empty  # which of the two is not known


def test_only_the_frame_of_a_page_came():
    import lxml.html
    menu = "".join(f"<li><a href='/{n}'>Lamps for room number {n}</a></li>" for n in range(20))
    doc = lxml.html.fromstring(f"<body><header>Lamp shop</header><div id='embed'></div><footer><ul>{menu}</ul><p>{A}</p></footer></body>")
    assert gaps.only_frame_left(f"{A}\n\n- Lamps for room number 3", doc)
    assert not gaps.only_frame_left(f"{B}\n\n- Lamps for room number 3", doc) and not gaps.only_frame_left("", doc)


# ------------------------------------------------- what the page's source looks like

def test_a_script_that_ends_like_an_empty_element():
    text = prepared(f"<p>{A}</p><p>{B}</p><script id='state' charSet='UTF-8' />window.__STATE__={{\"lamp\": \"burns\"}}</script><p>{C}</p>")
    assert "__STATE__" not in text and C in text
    whole = "<script src='a.js'/><p>text</p><script>b()</script>"
    assert gaps.open_scripts(whole) == whole


def test_code_in_a_locked_box_is_code():
    code = "int main() {\n    light(&lt;lamp&gt;);\n    return 0;\n}"
    assert "```\nint main() {\n    light(<lamp>);" in prepared(f"<p>{A}</p><textarea class='code-box' readonly>{code}</textarea><p>{B}</p><p>{C}</p>")
    for other in ("class='code-box'", "readonly class='republish'"):
        assert "int main" not in prepared(f"<p>{A}</p><textarea {other}>{code}</textarea><p>{B}</p><p>{C}</p>")


def test_white_space_of_the_source_makes_no_code():
    text = "# Lamp\n\n        \n            A line of the text.\n\n- item\n\n        still the item\n\n```\n            code\n```"
    assert gaps.no_stray_indents(text) == "# Lamp\n\nA line of the text.\n\n- item\n\n        still the item\n\n```\n            code\n```"


def test_the_times_of_a_log_go_back():
    def log(times):
        return "\n\n".join(f"## Step {n}\n\n{text}" + (f"\n\nPosted May 0{n}, 2026 - 16:4{n} UTC" if times else "") for n, text in enumerate((A, B, C, SENTENCE), 1))

    assert gaps.put_back(log(False), log(True)).count("Posted May") == 3  # what stands after the last paragraph stays out
    one = f"{A}\n\nPhoto taken at 16:40 by the lamp\n\n{B}"
    assert gaps.put_back(f"{A}\n\n{B}", one) == f"{A}\n\n{B}"


# ---------------------------------------------------------------- what the review of 0.4.0 found

def test_a_paragraph_stands_under_its_own_heading():
    page = f"## Which is best?\n\n{A}\n\n## Which is cheap?\n\n{B}\n\n## How long does it burn?\n\n{C}\n\nAnd so on: {SENTENCE}"
    article = f"## Which is best?\n\n{A}\n\n## How long does it burn?\n\n{C}\n\nAnd so on: {SENTENCE}"
    out = gaps.put_back(article, page)
    assert B not in out or f"## Which is cheap?\n\n{B}\n\n## How long" in out
    lost = f"## Which is best?\n\n{A}\n\n{C}"  # the headings were lost as well
    assert gaps.put_back(lost, page) == f"## Which is best?\n\n{A}\n\n## Which is cheap?\n\n{B}\n\n## How long does it burn?\n\n{C}"


def test_the_story_behind_a_linked_title_stays_out():
    assert gaps.put_back(f"{A}\n\n{C}", f"{A}\n\n### [Ten more lamps](https://example.test/ten)\n\n{B}\n\n{C}") == f"{A}\n\n{C}"


def test_a_paragraph_that_was_cut_at_a_link_stands_once():
    assert gaps.put_back(f"{A}\n\n{B[-45:]}\n\n{C}", f"{A}\n\n{B}\n\n{C}") == f"{A}\n\n{B}\n\n{C}"


def test_long_texts_take_no_longer_than_they_should():
    long = "\n\n".join(f"{n} {A} {n * 7}" for n in range(6000))
    start = time.process_time()
    gaps.put_back(long, long)
    gaps.told_by_scripts("<script>JSON.parse('" + '{\\"a\\":1},' * 12_000 + "')</script>", "")
    core.search_file('<script src="a" ' * 20_000, "https://x.example/")
    assert time.process_time() - start < 8


async def test_a_text_is_better_than_no_page(reader, monkeypatch):
    async def browser(url, want, timeout):
        return core.Page(url=url, ok=False, mode="browser", error="the page did not load in time")

    monkeypatch.setattr(reader, "_fetch_browser", browser)
    plain = core.Page(url="https://x.test/", ok=True, mode="http", status=200, markdown=f"{A}\n\n{B}\n\n{C}")
    plain.only_frame = True

    async def http(url, want, timeout, **kw):
        return plain

    monkeypatch.setattr(reader, "_fetch_http", http)
    page = await reader._read("https://x.test/", "auto", core.Want(), 20)
    assert page.ok and B in page.markdown and "frame" in page.note


def test_hidden_code_boxes_keep_that_they_are_hidden():
    box = '<textarea readonly class="code" style="display:none">one\ntwo\nthree</textarea>'
    assert 'style="display:none"' in gaps.typed_code(box)


def test_notes_only_when_they_say_something_true():
    whole = "".join(f"<p>{A} {n}</p><p>{B} {n}</p><p>{C} {n}</p>" for n in range(8))
    paid = '<script type="application/ld+json">{"@type":"NewsArticle","isAccessibleForFree":false}</script>'
    assert core.page_says(paid + whole, whole, "A story", False)[0] is None
    assert core.page_says(whole, whole, "404 Not Found - HTTP | MDN", False)[0] is None
    assert "subscribers" in core.page_says(f"{paid}<p>{A}</p>", A, "A story", False)[0]


def test_brackets_in_a_cell_keep_their_spaces():
    md = to_page(f'<p>{A}</p><p>{B}</p><table><tr><th>Test</th><th>Means</th></tr><tr><td><code>[ -f "$file" ]</code></td><td>a file</td></tr>'
                 "<tr><td><code>a[ i ]</code></td><td>an item</td></tr></table>", article=False).markdown
    assert '`[ -f "$file" ]`' in md and "`a[ i ]`" in md


@pytest.mark.parametrize("asked, final", [
    ("https://x.test/docs/guides/auth/overview", "https://x.test/docs/guides/auth"), ("https://x.test/docs/introduction", "https://x.test/docs/"),
    ("https://x.test/authentication", "https://x.test/docs/auth/overview")])
def test_ordinary_redirects_need_no_note(asked, final):
    assert core.led_elsewhere(asked, final, "Authentication") == ""


async def test_an_old_address_is_no_check_for_humans(reader):
    html = '<html><head><title>Moved</title><meta http-equiv="refresh" content="0; url=https://blog.test/posts/30-day-challenge/"></head></html>'
    assert (await reader._read_html(html, "https://blog.test/old", "http", core.Want(), 200)).error != core.HUMAN_CHECK


@pytest.mark.parametrize("code", ['<form action="https://[tenant]/search" role="search"><input name="q"></form>',
                                  '<script src="http://[x]/_static/documentation_options.js"></script>'])
def test_an_address_that_is_none_does_not_stop_the_reading(code):
    assert A in to_page(f"<p>{A}</p><p>{B}</p>{code}").markdown


def test_steps_go_under_a_short_heading_that_is_left():
    steps = [f"{n}. Do thing number {n} with the soup and stir it for a while" for n in range(1, 4)]
    text = f"# Soup\n\n{A}\n\n## Method"
    assert gaps.put_stated(text, f"{text}\n\n" + "\n\n".join(steps), [gaps.letters(s[3:]) for s in steps]) == f"{text}\n\n" + "\n\n".join(steps)


def test_a_heading_inside_a_list_is_not_lost():
    article = f"{A}\n\n- ### 1. The oil lamp\n\n{C}"
    assert gaps.put_back(article, f"{A}\n\n### 1. The oil lamp\n\n{B}\n\n{C}").count("The oil lamp") == 1
