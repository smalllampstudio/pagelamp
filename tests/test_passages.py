"""Asking a page a question: only the passages that answer it, in the page's own words."""
import http.server
import json
import re
import threading
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pagelamp import passages as ps
from pagelamp.cli import main
from pagelamp.core import Reader, Settings
from pagelamp.http_server import build_app
from pagelamp.judge import judge
from pagelamp.mcp_server import build_server

FILLER = ["The workshop opens at eight and the staff walk through the greenhouse before the first visitors come.",
          "Our tools are cleaned every evening, oiled once a week and kept in the long shed behind the house.",
          "Volunteers meet in the kitchen, where the coffee is strong and the talk is mostly about the weather."]
SHOP = "# Garden shop\n\nWe sell plants and tools.\n\n" + "\n\n".join(
    f"## {name}\n\n{answer}\n\n" + "\n\n".join(f"{f} ({name} {n})" for n in range(4) for f in FILLER)
    for name, answer in [
        ("Delivery", "Parcels leave our greenhouse on Tuesdays and arrive within three working days."),
        ("Returns", "You can send a plant back within 14 days. We pay the money back to the same card."),
        ("Opening hours", "The shop is open from 9:30 to 18:00, on Sundays it is closed."),
        ("Watering", "Give a fern half a litre twice a week; a cactus needs water only once a month."),
        ("Prices", "| Plant | Size | Price |\n|---|---|---|\n| Fern | 30 cm | £12.50 |\n| Cactus | 10 cm | £4.00 |\n| Olive tree | 150 cm | £89.00 |"),
        ("Order by machine", "Send the order as JSON:\n\n```python\nshop.order(plant='fern', amount=2)\n```")])


def ask(text, question, limit=700, title=""):
    ranked = ps.rank(text, question, title)
    return ps.show(text, ps.pick(ranked, limit), title), ps.sure(ranked, question, [text])


@pytest.mark.parametrize("question, answer", [
    ("How long do I have to return something?", "within 14 days"),
    ("When will my parcel arrive?", "three working days"),
    ("Is the shop open on Sunday?", "on Sundays it is closed"),
    ("How often should I water a cactus?", "only once a month"),
    ("How much is an olive tree?", "£89.00"),
    ("What does an order look like in Python?", "shop.order(plant='fern', amount=2)")])
def test_the_answer_is_among_the_passages(question, answer):
    text, sure = ask(SHOP, question)
    assert answer in text and sure is not False
    assert len(text) < len(SHOP) / 6


def test_a_question_the_page_does_not_answer_is_said():
    assert ask(SHOP, "Which programming language was invented by Guido van Rossum?")[1] is False


def test_passages_are_the_pages_own_text_in_its_order():
    ranked = ps.rank(SHOP, "How long do returns and delivery take?")
    chosen = ps.pick(ranked, 1500)
    assert [p.start for p in chosen] == sorted(p.start for p in chosen)
    text = ps.show(SHOP, chosen)
    for p in chosen:
        assert SHOP[p.start:p.end].strip("\n") in text
    assert "[…]" in text  # something was left out between them


def test_rows_of_a_table_keep_their_header():
    table = "# T\n\n| Name | Limit |\n|---|---|\n" + "\n".join(f"| option{n} | {n * 7} |" for n in range(200))
    text, _ = ask(table, "What is the limit of option150?", 1500)
    assert "| Name | Limit |\n|---|---|" in text and "| option150 | 1050 |" in text


def test_every_character_of_a_page_is_in_a_piece():
    pieces = ps.cut(SHOP)
    inside = "".join(p.head + SHOP[p.start:p.end] for p in pieces)
    for line in SHOP.split("\n"):
        assert line.startswith("#") or line in inside
    assert all(a.end <= b.start for a, b in zip(pieces, pieces[1:]))


@pytest.mark.parametrize("text", ["", "\n\n", "# Only a heading", "|", "```", "```\ncode without an end", "- a\n- b", "x" * 5000, "a\r\nb\r\n\r\nc"])
def test_odd_texts_do_not_fail(text):
    ask(text, "What is this?")
    assert "".join(text[p.start:p.end] for p in ps.cut(text)).split() == [w for w in text.split() if not text.startswith("# ")]


@pytest.mark.parametrize("question", ["?", "the", "what is it", "🌿", "a" * 1000, "C++ & <b>?"])
def test_odd_questions_do_not_fail(question):
    ask(SHOP, question)


def test_other_languages_are_found_by_their_words():
    german = SHOP + "\n\n## Rückgabe\n\nDie Rückgabefrist beträgt 14 Tage nach der Lieferung."
    text, sure = ask(german, "Wie lange ist die Rückgabefrist?")
    assert "beträgt 14 Tage" in text
    chinese = "# 商店\n\n" + "\n\n".join(["我们每天早上八点开门，欢迎参观温室。" * 9] * 9) + "\n\n退货期限是十四天，运费由我们承担。"
    text, sure = ask(chinese, "退货期限是多久？")
    assert "十四天" in text and sure


@pytest.mark.parametrize("question, answer", [
    ("退货期限是多久？", "within 14 days"), ("Combien coûte un olivier ?", "£89.00"), ("Wie oft soll ich einen Kaktus gießen?", "only once a month")])
def test_a_question_in_another_language_than_the_page(question, answer):
    text, sure = ask(SHOP, question)
    assert answer in text and sure is not False


@pytest.mark.parametrize("question", [
    "Do you sell gift cards?", "What is the phone number of the shop?", "How much does a palm tree cost?"])
def test_a_page_without_the_answer_is_not_said_to_answer(question):
    """The shop has prices, plants and hours, so the words are near, but it does not say this."""
    assert ask(SHOP, question)[1] is not True


@pytest.mark.parametrize("question", [
    "Is my succulent all right if it only gets a drink every four weeks?", "I changed my mind, how long do I have to get my cash back?"])
def test_an_answer_in_other_words_is_not_called_missing(question):
    """Half of 32 such questions were, although the answer stood in the passages."""
    assert ask(SHOP, question)[1] is not False


def test_without_the_models_words_still_find_it(monkeypatch):
    monkeypatch.setattr(ps, "judge", lambda name: None)
    text, sure = ask(SHOP, "How often does a cactus need water?")
    assert "only once a month" in text and sure is None


def test_the_models_judge_as_their_authors_do():
    """The example in the models' own description: 8.6 for the passage that answers, -4.3 for the other."""
    scores = judge("second").scores("How many people live in Berlin?", [
        "Berlin has a population of 3,520,031 registered inhabitants in an area of 891.82 square kilometers.",
        "New York City is famous for the Metropolitan Museum of Art."])
    assert abs(scores[0] - 8.6) < 0.6 and scores[1] < -4


@pytest.fixture(scope="module")
def shop():
    html = "<html><head><title>Garden shop</title></head><body><main>" + re.sub(
        r"## (.*)", r"<h2>\1</h2>", "\n".join(f"<p>{x}</p>" if not x.startswith("#") else x for x in SHOP.replace("# Garden shop", "", 1).split("\n\n") if x[:1] not in "|`" and x.strip())
    ) + '<p>Read <a href="/terms/very/long/address">the terms</a> on returns.</p></main></body></html>'
    short = "<html><title>Note</title><main><p>" + "We are closed today because of the storm. " * 8 + "</p></main></html>"

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = {"/shop": html, "/note": short}.get(self.path, "").encode()
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


SETTINGS = dict(allow_private_hosts=True, per_host_delay=0)


async def test_read_with_a_question(shop):
    async with Reader(Settings(**SETTINGS)) as reader:
        page = await reader.read(f"{shop}/shop", question="How long do I have to return something?", max_chars=800)
        whole = await reader.read(f"{shop}/shop", links=False)
        note = await reader.read(f"{shop}/note", question="Why are you closed?")
        part = await reader.read(f"{shop}/shop", section="Watering", question="How often?", max_chars=500)
        with pytest.raises(ValueError):
            await reader.read(f"{shop}/shop", question="x", outline=True)
        with pytest.raises(ValueError):
            await reader.read(f"{shop}/shop", question="x" * 1001)
    assert "within 14 days" in page.markdown and page.chars < 1000 and page.answered is True
    assert page.total_chars == len(whole.markdown)
    for p in page.passages:
        assert whole.markdown[p["start"]:p["start"] + p["chars"]].strip() in page.markdown
    assert "/terms/very" not in page.markdown
    assert note.markdown.count("storm") == 8 and note.answered is None  # a short page comes whole
    assert "Parcels" not in part.markdown and "fern" in part.markdown
    assert "passages" in page.to_dict() and "passages" not in whole.to_dict() and "answered" not in whole.to_dict()


async def test_the_question_over_mcp_and_http(shop):
    server = build_server(Settings(**SETTINGS))
    try:
        text = str(await server.call_tool("read_page", {"url": f"{shop}/shop", "question": "When will my parcel arrive?"}))
        assert "three working days" in text and "Passages that fit the question" in text
        text = str(await server.call_tool("read_page", {"url": f"{shop}/shop", "question": "Who won the chess championship in 1972?"}))
        assert "may be about something else" in text
        text = str(await server.call_tool("read_pages", {"urls": [f"{shop}/shop", f"{shop}/note"], "question": "Is it open on Sunday?"}))
        assert "on Sundays it is closed" in text and "storm" in text
    finally:
        await server._pagelamp_reader.close()
    async with TestClient(TestServer(build_app(Settings(**SETTINGS)), host="127.0.0.1")) as client:
        got = await (await client.get("/read", params={"url": f"{shop}/shop", "question": "When will my parcel arrive?"})).json()
        assert "three working days" in got["markdown"] and got["passages"] and got["answered"] is True
        bad = await client.get("/read", params={"url": f"{shop}/shop", "question": "x" * 1001})
        assert bad.status == 400


def test_the_question_on_the_command_line(shop, tmp_path, capsys):
    file = tmp_path / "shop.md"
    file.write_text(SHOP, encoding="utf-8")
    with pytest.raises(SystemExit):
        main([str(file), "--ask", "How much is an olive tree?", "--max-chars", "900"])
    assert "£89.00" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main([f"{shop}/shop", "--allow-private", "--ask", "Who won the chess championship in 1972?", "--json"])
    assert json.loads(capsys.readouterr().out)["answered"] is False
    with pytest.raises(SystemExit):
        main([f"{shop}/shop", "--allow-private", "--ask", "Who won the chess championship in 1972?"])
    out = capsys.readouterr()
    assert "something else" in out.err and "passages, " in out.out
    for wrong in (["--ask", "x", "--outline"], ["--ask", " "], ["--ask", "x", "--start", "5"]):
        with pytest.raises(SystemExit) as stop:
            main([str(file), *wrong])
        assert stop.value.code == 2


# ---------------------------------------------------------------- what the review of 0.4.0 found

def test_text_without_sentences_is_cut():
    for text in ("\n".join(f"12:{n % 60:02} worker {n % 9} finished job {n}" for n in range(5000)), ", ".join(f"lamp {n}" for n in range(9000)),
                 "| " + "lamp " * 9000 + "|", "x" * 60_000):
        shown, _ = ask(text, "Which worker was slow with lamp 7?", 2000)
        assert len(shown) <= 2300
        cut = ps.cut(text)
        assert max(p.end - p.start for p in cut) < 5000 and "".join(text[p.start:p.end] for p in cut).replace("\n", "") == text.replace("\n", "")


def test_a_part_of_a_long_block_of_code_has_its_fences():
    code = "\n\n".join(f"def step_{n}(user):\n    # {what}\n    user.active = {n}\n    return user" for n, what in enumerate(
        ["open the door"] * 30 + ["cancel the subscription of a user"] + ["close the door"] * 30))
    text = f"# Users\n\n{SHOP}\n\n## Code\n\n```python\n{code}\n```\n\n## End\n\n" + "\n\n".join(FILLER)
    shown, _ = ask(text, "Which function will cancel the subscription of a user?", 2500)
    assert shown.count("```") % 2 == 0 and "cancel the subscription" in shown
    before = shown[:shown.index("cancel the subscription")]
    assert before.count("```") % 2 == 1 and before.rstrip(" #\n").endswith("def step_30(user):")


def test_code_beside_a_small_table_keeps_its_indents():
    code = "```python\ndef retry(n):\n    for i in range(n):\n        send()\n```"
    text = SHOP + f"\n\n## Retry\n\n{code}\n\n| Note | It waits longer   each time |"
    assert code in ask(text, "How do I retry sending?")[0]


def test_cells_keep_their_text():
    row = "| `-----BEGIN CERTIFICATE-----` | two  spaces |"
    assert ps._slim(f"| File        | Note |\n|-------------|------|\n{row}") == f"| File | Note |\n|---|---|\n{row}"


def test_the_heading_shows_what_a_passage_is_about():
    text = "\n\n".join(f"## {name}\n\nRun {what} as administrator.\n\n" + "\n\n".join(f"{f} ({name} {n})" for n in range(9) for f in FILLER)
                       for name, what in (("Linux", "setup.sh"), ("Windows", "setup.exe")))
    shown, _ = ask(text, "What do I run as administrator?", 1800, "Install on Linux and Windows")
    assert "## Windows\n\nRun setup.exe" in shown


def test_a_quote_ends_with_its_marks():
    said = " ".join(f'The clerk said "refunds take {n} days." Nobody asked why it was so.' for n in range(60))
    assert all(said[p.start:p.end].count('"') % 2 == 0 for p in ps.cut(said))


@pytest.mark.parametrize("question, english", [
    ("How long do refunds take?", True), ("refund time", True), ("Wie lange dauert die Rückerstattung?", False),
    ("¿Cuánto tarda el reembolso?", False), ("Quel est le délai de remboursement ?", False)])
def test_which_questions_the_models_read(question, english):
    assert ps.is_english(question) is english


def test_a_word_without_end_takes_no_time():
    start = time.process_time()
    judge("first").numbers("ab" * 1_000_000, 100)
    ps.cut("| a | b |\n|" + "-" * 200_000 + "x\n| 1 | 2 |")
    assert time.process_time() - start < 8


async def test_code_in_a_file_is_not_taken_for_a_link(tmp_path):
    source = "\n".join(f"def f{n}(name, event):\n    return handlers[name](event)  # {FILLER[n % 3]}" for n in range(80))
    async with Reader(Settings()) as reader:
        page = await reader.read_bytes(source.encode(), "tool.py", question="What does f7 return?")
    assert "handlers[name](event)" in page.markdown


@pytest.mark.parametrize("question", ["Los Angeles population", "war in Ukraine casualties", "o ring size chart", "pour over coffee ratio", "Where is La Paz?"])
def test_english_with_words_of_other_languages(question):
    assert ps.is_english(question)


def test_code_on_one_line_is_cut():
    text = SHOP + "\n\n```json\n" + json.dumps({f"lamp{n}": n for n in range(9000)}) + "\n```"
    shown, _ = ask(text, "What is lamp77?", 2000)
    assert len(shown) < 3500 and shown.count("```") % 2 == 0


def test_a_cut_inside_a_sentence_makes_no_paragraph():
    text = " ".join(f"w{n}" for n in range(1500))
    assert ps.show(text, ps.cut(text)) == text


def test_the_words_that_came_along_count_as_much_as_the_question():
    """The answer names things in terms that the question does not know."""
    parts = "\n\n".join(f"## Part {n}\n\nA page about your card, your money and the account you share at home, part {n}. It is all in the app." for n in range(12))
    text = f"# Help\n\n{parts}\n\n## Probate\n\nThe executor sends us the death certificate; then we release the estate to the heirs.\n\n{parts}"
    from pagelamp import passages as ps
    ranked = ps.rank(text, "My father is gone. How do I get the money he kept on his card with you?", "Help", words=("deceased", "death certificate", "estate", "executor"))
    assert "death certificate" in text[ranked[0].start:ranked[0].end]
