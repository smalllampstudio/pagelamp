import subprocess
import sys
from urllib.parse import parse_qs, urlparse

from pagelamp.report import ISSUES, issue_url


def _fields(address):
    assert address.startswith(ISSUES + "?")
    q = parse_qs(urlparse(address).query)
    return q["title"][0], q["body"][0]


def test_issue_has_what_went_wrong_and_versions_but_no_page_text():
    title, body = _fields(issue_url("https://shop.example/p/1", mode="browser", ok=False,
                                    error="the site asked for a human check"))
    assert title == "Page not read well: shop.example"
    assert "https://shop.example/p/1" in body and "browser" in body
    assert "human check" in body and "PageLamp" in body and "Python" in body


def test_issue_address_stays_short_enough_for_github():
    address = issue_url("https://example.com/" + "a" * 9000, error="x" * 9000)
    assert len(address) <= 7000 + 200


def test_cli_report_prints_the_address_without_reading_or_opening():
    out = subprocess.run([sys.executable, "-m", "pagelamp", "report", "https://example.com/x",
                          "--no-read", "--no-open"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().startswith(ISSUES)
    assert "nothing is sent until you press Submit" in out.stderr


async def test_failed_read_points_to_report(site):
    import asyncio
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pagelamp", "read", "--allow-private", f"{site}/forbidden",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _, err = await asyncio.wait_for(proc.communicate(), 60)
    assert "could not read" in err.decode() and "pagelamp report" in err.decode()


def test_tokens_in_the_address_stay_out_of_the_issue():
    title, body = _fields(issue_url("https://user:pw@example.com/p?token=SECRET#frag"))
    assert "SECRET" not in title + body and "pw" not in title + body and "frag" not in body
    assert title == "Page not read well: example.com"
    assert "https://example.com/p (query left out)" in body


def test_non_ascii_address_is_cut_to_fit_and_keeps_the_footer():
    address = issue_url("https://example.com/" + "é" * 9000, error="é" * 500)
    assert len(address) <= 7000
    assert "PageLamp" in _fields(address)[1]


def test_hint_is_quoted_and_skipped_for_local_causes():
    from pagelamp.report import hint
    assert hint("http://h.example/a?x=1&y=2", "HTTP 500") == \
        "if this page should be readable, tell us: pagelamp report 'http://h.example/a?x=1&y=2'"
    assert hint("https://h.example/", "this page needs the headless browser; run `pagelamp setup` once") == ""
    assert hint("https://h.example/", "could not find the host h.example") == ""
    assert hint("/tmp/x.html", "there is no such file") == ""


def test_cli_report_refuses_a_file_path():
    out = subprocess.run([sys.executable, "-m", "pagelamp", "report", "file:///tmp/x.html", "--no-open"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 2 and "only http" in out.stderr and "Traceback" not in out.stderr
