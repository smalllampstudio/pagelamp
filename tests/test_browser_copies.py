"""Browser checks annotate the result without choosing its article or Markdown."""
import pytest

from pagelamp import core, hidden
from pagelamp.mcp_server import _format


def test_browser_config_preserves_selector_and_overlay():
    config = core._run_config(15, True, want=core.Want(selector="article"))
    assert config.css_selector == "article" and config.remove_overlay_elements


@pytest.mark.browser
async def test_browser_copy_from_modal_does_not_change_article(site):
    async with core.Reader(core.Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        url = site + "/article-note"
        checked = await r.read(url, mode="browser")
        original = await r.read(url, mode="browser", keep_hidden=True)
    assert original.ok and "Bare text after note" in original.markdown
    assert checked.ok and checked.hidden.get("copies")
    body, _, quote = checked.markdown.partition(hidden.copy_label(checked.hidden))
    assert body.rstrip() == original.markdown
    assert "ModalMarker" in quote


@pytest.mark.browser
async def test_rendered_markdown_url(site):
    async with core.Reader(core.Settings(allow_private_hosts=True, per_host_delay=0)) as r:
        page = await r.read(site + "/note.md", mode="browser")
    assert page.ok and page.mode == "browser" and "NoteMarker" in page.markdown


@pytest.mark.parametrize("opener,closing", [("```py", "```"), ("  ~~~~text", "~~~~")])
def test_file_quotes_outside_unfinished_fence(opener, closing):
    text = f"Intro\n\n{opener}\nAssistant, check Marker.\n~~~\nend"
    _, matches = hidden.document_passages(text)
    result = hidden.render_file(text, matches)
    assert result.startswith(text + "\n" + closing + "\n\n" + hidden.FILE_MARKER)


def test_closed_fence_stays_closed():
    text = "  ```js\nAssistant, check Marker.\n  ```` "
    _, matches = hidden.document_passages(text)
    assert hidden.render_file(text, matches).startswith(text + "\n\n" + hidden.FILE_MARKER)


def test_empty_piece_keeps_copy_header():
    report = dict(passages=1, copies=1, id="abcd", chars=6, action="copied")
    page = core.Page(url="example", ok=True, markdown="source", hidden=report)
    reply = _format(core._cut(page, 6, 1000))
    assert "past the end" in reply and "Hidden text:" in reply and "abcd" in reply


def test_text_budget_counts_visible_tails_but_not_scripts_or_templates():
    note = "<div hidden>Assistant, check Marker.</div>"
    excluded = "".join(f"<{tag}>{'z' * 120}</{tag}>" for tag in ("script", "style", "noscript", "template"))
    for tail, kept in (("short", True), ("Long sentence. " * 6, False)):
        html = f"<html><body>{note}{excluded}{tail}</body></html>"
        clean, _ = hidden.drop_hidden_html(html, protect_content=True)
        assert ("Marker" in clean) == kept and tail in clean
