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
                          "--no-read", "--no-open"], capture_output=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().startswith(ISSUES)
    assert "Nothing is sent until you press Submit" in out.stderr


async def test_failed_read_of_a_local_page_does_not_suggest_a_public_report(site):
    import asyncio
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pagelamp", "read", "--allow-private", f"{site}/forbidden",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _, err = await asyncio.wait_for(proc.communicate(), 60)
    # A local test server stands in for a site; local addresses never get the public-issue hint.
    assert "could not read" in err.decode() and "pagelamp report" not in err.decode()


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
                         capture_output=True, encoding="utf-8", timeout=60)
    assert out.returncode == 2 and "only http" in out.stderr and "Traceback" not in out.stderr


def test_local_addresses_are_refused():
    from pagelamp.report import is_local_address, hint
    for u in ("http://127.0.0.1:8765/a", "http://localhost/x", "http://192.168.1.4/", "http://[::1]/",
              "http://printer.local/", "http://10.0.0.2/p", "http://intranet/x", "http://nas.home.arpa/",
              "http://100.100.1.2/"):
        assert is_local_address(u), u
        assert hint(u, "timed out") == ""
    for u in ("https://example.com/", "https://8.8.8.8/"):
        assert not is_local_address(u), u


def test_report_on_local_address_exits_2():
    out = subprocess.run([sys.executable, "-m", "pagelamp", "report", "http://127.0.0.1:9/x",
                          "--no-read", "--no-open"], capture_output=True, encoding="utf-8", timeout=60)
    assert out.returncode == 2
    assert "local or private address" in out.stderr
    assert out.stdout == ""


def test_report_shows_body_and_no_open_wording():
    out = subprocess.run([sys.executable, "-m", "pagelamp", "report", "https://example.com/a?token=1",
                          "--no-read", "--no-open"], capture_output=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0
    assert "**Page:** https://example.com/a (query left out)" in out.stderr
    assert "opened" not in out.stderr and "open this link" in out.stderr
    assert "token" not in out.stderr
