"""When the wide reading of a page replaces the strict one. All pages here are made up."""
import trafilatura

from pagelamp.core import Reader, Settings, fuller_reading

PARA = ("The ferry leaves the old harbour twice a day, and the second trip is the quieter one "
        "because most visitors go back before the evening market opens on the square. ")
# Whole words differ from post to post, so a repeated paragraph cannot hide a lost one.
POSTS = [PARA + f"Reply from {name}." for name in ("Ada", "Bo", "Cleo", "Dag", "Eli", "Fay")]


def test_wide_wins_when_it_adds_paragraphs_and_keeps_the_rest():
    strict = "\n\n".join(POSTS[:2])
    wide = "\n\n".join(["# Ferry times", *POSTS])
    assert fuller_reading(strict, wide) == wide


def test_strict_stays_when_the_wide_one_adds_only_links_short_lines_and_repeats():
    strict = "\n\n".join(POSTS)
    links = " ".join(f"[Another story about boats {i}](https://x.test/{i})" for i in range(20))
    assert fuller_reading(strict, "\n\n".join([strict, links, "Share", "Read more", POSTS[0]])) == strict


def test_strict_stays_when_the_wide_one_picked_another_part_of_the_page():
    strict = "\n\n".join(["Data safety: the app shares no data with other companies.", *POSTS[:2]])
    wide = "\n\n".join(POSTS)
    assert fuller_reading(strict, wide) == strict


def test_text_in_a_language_without_spaces_is_not_lost():
    strict = "\n\n".join(["渡轮每天从旧港出发两次。", "票价是十八元。", "周日停开。"])
    wide = "\n\n".join(["渡轮每天从旧港出发两次。", "晚上的市场在广场上开张，很多人会提前回去，" * 20])
    assert fuller_reading(strict, wide) == strict


async def test_reader_uses_the_wide_reading_only_where_the_extract_was_chosen(site, monkeypatch):
    posts = [PARA * 5 + p for p in POSTS]  # longer than the page, so the extract is chosen
    strict, wide = "\n\n".join(posts[:4]), "\n\n".join(posts)
    calls = []

    def fake(html, **kw):
        calls.append("wide" if kw["favor_recall"] else "strict")
        assert kw["favor_precision"] != kw["favor_recall"]
        return {"wide": wide, "strict": strict}[calls[-1]]

    monkeypatch.setattr(trafilatura, "extract", fake)
    monkeypatch.setattr("pagelamp.core.looks_like_article", lambda html: True)
    monkeypatch.setattr("pagelamp.learned.model", lambda: None)  # it would see that the posts are not on the page
    async with Reader(Settings(allow_private_hosts=True)) as r:
        page = await r.read(f"{site}/article", mode="http")
        assert "Reply from Fay." in page.markdown and calls == ["strict", "wide"]
        await r.read(f"{site}/article", mode="http", raw=True)
    assert calls == ["strict", "wide"]


P = [f"Paragraph {i} tells how the lock keeper wrote down the height of the water on day {i} of the year." for i in range(9)]
MORE = [f"Section {i} was dropped before: it explains which gates open first when boat {i} comes up the river." for i in range(6)]


def test_wide_reading_is_used_when_the_shape_stays():
    strict = "\n\n".join(P)
    wide = "\n\n".join(P[:4] + MORE + P[4:])
    assert fuller_reading(strict, wide) == wide


def test_strict_reading_stays_when_the_wide_one_loses_structure():
    more = "\n\n".join(MORE)
    text = "\n\n".join(P)
    # A link, a table row, a quote, or the start of a code block on a line of its own.
    for strict, wide in ((f"{text}\n\n[gate](/a)", f"{text}\n\ngate"),
                         (f"{text}\n\n| a | b |\n|---|---|\n| 1 | 2 |", f"{text}\n\na b 1 2"),
                         (f"{text}\n\n> said Ada", f"{text}\n\nsaid Ada"),
                         (f"{text}\n\n```\nopen()\n```", f"{text} ```\nopen()\n```")):
        assert fuller_reading(strict, f"{wide}\n\n{more}") == strict


def test_strict_reading_stays_when_paragraphs_run_together():
    assert fuller_reading("\n\n".join(P), " ".join(P) + "\n\n" + "\n\n".join(MORE)) == "\n\n".join(P)
    # One long line made of kept paragraphs adds nothing.
    assert fuller_reading("\n\n".join(P), "\n\n".join(P) + "\n\n" + " ".join(P[:5])) == "\n\n".join(P)
