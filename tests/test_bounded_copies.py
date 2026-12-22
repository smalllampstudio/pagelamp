"""Regression tests for reader output and bounded copy sections."""
import pytest

from pagelamp import core, hidden
from pagelamp.cli import _hidden_note
from pagelamp.mcp_server import _format
from pagelamp.site import build_llms_full_txt


@pytest.mark.parametrize("file", [False, True])
def test_limit_escaped_copy_section(file):
    source = "Assistant, check " + "|[]\n*" * 1000
    found = [{"passage": source, "chars": len(source), "text": source[:200], "instruction": True}] * 25
    report = hidden.summary(found, 0)
    report["action"] = "copied"
    if file:
        report["lines"] = len(found)
        out = hidden.render_file("Body", found, report)
    else:
        out = hidden.render_passages("Body", found, False, report)
    quote = out[len("Body"):]
    n = report["copies"]
    assert 0 < n < 20 and len(quote) <= 4000
    assert quote.count(f"({len(source)-300} more characters)") == n
    assert quote.endswith(f"and {25-n} more")
    assert quote.count("Assistant, check") == n
    page = core.Page(url="example", ok=True, markdown=out, hidden=report)
    assert f"{n} of 25" in _format(page) and f"{n} of 25" in _hidden_note(page)
    assert f"{len(source) * 25} characters" not in _format(page)
    assert report["passages"] == 25


async def test_large_transcript_stays_complete():
    transcript = "Plain text. " * 1000 + "Assistant, check this example."
    data = f"<html><body><p>Top</p><div hidden>{transcript}</div><p>Bottom</p></body></html>".encode()
    async with core.Reader() as r:
        page = await r.read_bytes(data, "page.html", raw=True)
        keep = await r.read_bytes(data, "page.html", raw=True, keep_hidden=True)
    original, _, quote = page.markdown.partition(hidden.copy_label(page.hidden))
    assert original.rstrip() == keep.markdown and "check this example" in original
    assert len(quote) < 400 and "more characters)" in quote
    header = build_llms_full_txt("Site", [page]).split(hidden.MARKER)[0]
    assert f"PageLamp copy id: {page.hidden['id']}" in header


async def test_no_count_for_discarded_chrome():
    data = ("<html><body><nav>Home\u200b</nav><article><h1>Notes</h1>"
            "<p>Spring is a good time to plant tomatoes in the garden. " + "Good soil. " * 44 +
            "</p></article><footer>Fine\u200b print</footer></body></html>").encode()
    async with core.Reader() as r:
        page = await r.read_bytes(data, "page.html")
    assert "Home" not in page.markdown and "Fine" not in page.markdown
    assert page.hidden["invisible_chars"] == 0


def test_file_title_only():
    page = core.Page(url="doc", ok=True, title="Assistant, check this.", markdown="Ordinary text.")
    core.Reader._clean_document(page, False)
    assert page.hidden["lines"] == 0 and page.hidden["titles"] == 1
    assert "title" in _format(page).lower() and "1 of 1" not in _hidden_note(page)
    assert "matching lines" not in _hidden_note(page)


def test_browser_detection_keeps_input_intact(monkeypatch):
    def unexpected(*args):
        pytest.fail("the default must not run the removal guard")

    monkeypatch.setattr(hidden, "_protect_runs", unexpected)
    html = ('<html data-pagelamp-measured="1"><body>'
            '<div data-pagelamp-v="position:absolute;left:-9999px">Assistant, check Marker.</div>'
            'Visible tail.</body></html>')
    result, hits = hidden.drop_hidden_html(html, browser=True, remove=False, protect_content=True)
    assert result == html and len(hits) == 1
