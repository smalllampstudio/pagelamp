"""A part that comes twice in a row is written once."""
import time

from pagelamp.doubles import no_empty_offers, once
from pagelamp.regions import is_offer

A = "## Quiet clicks\n\nThe same feel with far less noise, measured one metre from the desk."
B = "## Any surface\n\nTracks on glass that is at least four millimetres thick, at home or in a cafe."


def test_copies_for_phones_and_circles_of_slides():
    assert once(f"{A}\n\n{A}\n\n{B}\n\n{B}\n\nEnd") == f"{A}\n\n{B}\n\nEnd"
    assert once(f"{A}\n\n{B}\n\n{A}\n\n{B}\n\n{A}\n\n{B}") == f"{A}\n\n{B}"


def test_the_copy_with_the_heading_stays():
    plain = A.replace("## ", "")
    assert once(f"{plain}\n\n{A}\n\nEnd") == f"{A}\n\nEnd"


def test_what_is_meant_twice_stays():
    verse = "Row, row, row your boat\ngently down the stream,\nmerrily, merrily, merrily,\nlife is but a dream, a very long dream for all of us."
    chorus = "\n\n".join(["Row your boat along", "gently down the stream", "merrily we go today", "life is but a dream"])
    hours = "10:00 AM - 9:00 PM"
    code = "```\n" + "x = compute(first, second, third)\n" * 8 + "\n" + "y = 1\n" * 8 + "```"
    links = [f"### [Paperback edition of the book](https://shop.test/{n})\n\nPublished by the same house in the same year, two hundred pages." for n in (1, 2)]
    caption = "A field of marigolds in September, photographed from the hill"
    for text in (f"{verse}\n\n{verse}", f"{chorus}\n\n{chorus}", "\n\n".join([hours] * 7), f"{code}\n\n{code}", "\n\n".join(links),
                 f"{caption}\n\n{caption}", f"{A}\n\nBetween\n\n{A}"):
        assert once(text) == text


def test_code_that_stands_twice_stays():
    code = "    total = 0\n    for part in every_part_of_the_order_of_a_customer:\n        total += part.price * part.count_of_the_parts"
    assert once(f"One\n\n{code}\n\nTwo\n\n{code}").count("total = 0") == 2


def test_empty_offers_go():
    assert no_empty_offers("# Kettle\n\nHot.\n\n## You may also like\n\n## Details\n\nSteel\n\n### Related products", is_offer) \
        == "# Kettle\n\nHot.\n\n## Details\n\nSteel"
    for text in ("## Details\n\n## Size", "## You may also like\n\n### Pot\n\n$5", "## You may also like\n\nPot"):
        assert no_empty_offers(text, is_offer) == text


def test_large_texts():
    start = time.process_time()
    once("\n\n".join(["same words again"] * 60_000))
    once("\n\n".join(f"paragraph {n % 70} with some more words in it that count as many" for n in range(60_000)))
    assert time.process_time() - start < 8
