"""The browser that PageLamp starts itself: it finds one, keeps to public addresses and leaves nothing behind."""
import asyncio
import io
import json
import os
import subprocess
import sys
import time
import zipfile

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from pagelamp import browser as b
from pagelamp import core
from pagelamp.browser import NO_BROWSER
from pagelamp.core import PRIVATE_ERROR, Reader, Settings

OPEN = Settings(allow_private_hosts=True, per_host_delay=0)
WORDS = "<p>The lamp is filled with oil and lit in the evening, and it burns until the morning.</p>" * 8
END = ".exe" if os.name == "nt" else ""


@pytest.fixture
async def pages():
    app = web.Application()

    def add(path, body, status=200, headers=None):
        async def handler(_request):
            return web.Response(text=body, content_type="text/html", status=status, headers=headers)
        app.router.add_get(path, handler)

    add("/late", f"<title>Late</title><div id=app></div><script>setTimeout(() => app.innerHTML = `<h1>Late</h1>{WORDS}`, 800)</script>")
    add("/slow-part", f"<title>Slow</title><h1>Slow</h1>{WORDS}<div id=more></div>"
                      "<script>fetch('/wait').then(r => r.text()).then(t => more.innerHTML = '<p>' + t + '</p>')</script>")
    add("/moved", "<title>Old</title><script>location.replace('/late')</script>")
    add("/alert", f"<title>Asks</title><script>alert('hello')</script><h1>Asks</h1>{WORDS}")
    add("/error", f"<title>Gone</title><h1>Not here</h1>{WORDS}", status=404)
    add("/to-private", "", status=302, headers={"Location": "http://localhost:8080/secret"})
    add("/hangs", f"<title>Hangs</title><h1>Hangs</h1>{WORDS}<script async src='/never.js'></script>")

    add("/later", f"<div id=app></div><script>setTimeout(() => app.innerHTML = `<h1>Later</h1>{WORDS}`, 1700)</script>")
    add("/polls", f"<h1>Polls</h1>{WORDS}<script>setInterval(() => fetch('/late'), 100)</script>")

    add("/breaks", f"<title>Breaks</title><h1>Breaks</h1>{WORDS}<script>document.body.innerHTML = ''; throw Error('x')</script>")
    add("/asks", "<body><form><p>This question is for testing whether you are a human visitor.</p>"
                 "<label>What code is in the image? <input></label><button>submit</button></form></body>")
    add("/grows", f"""<h1>Grows</h1><div id=list>{WORDS}<p style="margin-top:4000px">The first part ends.</p></div><p id=end>End</p>
        <script>new IntersectionObserver((seen, watcher) => {{ if (seen[0].isIntersecting) {{
            watcher.disconnect(); list.insertAdjacentHTML('beforeend', '<p>The second part of the list came.</p>') }}
        }}).observe(end)</script>""")
    add("/scrolls", f"""<h1>Scrolls</h1><div id=list>{WORDS}<p style="margin-top:4000px">The first part ends.</p></div>
        <script>addEventListener('scroll', () => {{ if (scrollY > 1000) list.insertAdjacentHTML('beforeend', '<p>More came down there.</p>') }})</script>""")
    add("/window", f"<h1>Window</h1>{WORDS}<div style='height:5000px'></div><p id=size></p>"
                   "<script>addEventListener('resize', () => size.textContent = 'resized')</script>")

    async def wait(_request):
        await asyncio.sleep(1.5)
        return web.Response(text="Loaded later than the page itself, as comments often are.")

    async def never(_request):
        await asyncio.sleep(60)

    app.router.add_get("/wait", wait)
    app.router.add_get("/never.js", never)
    server = TestServer(app)
    await server.start_server(shutdown_timeout=0.1)
    yield str(server.make_url("")).rstrip("/")
    await server.close()


@pytest.mark.browser
async def test_waits_for_what_scripts_add(pages):
    async with Reader(OPEN) as r:
        late, slow, moved, alert = await asyncio.gather(
            *(r.read(pages + path, mode="browser") for path in ("/late", "/slow-part", "/moved", "/alert")))
    assert late.ok and late.title == "Late" and late.status == 200 and "burns until the morning" in late.markdown
    assert "Loaded later than the page" in slow.markdown
    assert moved.ok and moved.url.endswith("/late") and "burns until" in moved.markdown
    assert alert.ok and "burns until" in alert.markdown


@pytest.mark.browser
async def test_a_part_that_never_comes_does_not_lose_the_page(pages):
    async with Reader(OPEN) as r:
        page = await r.read(pages + "/hangs", mode="browser", timeout=4)
        gone = await r.read(pages + "/error", mode="browser")
        missing = await r.read(pages + "/late", mode="browser", wait_for=".nothing", timeout=3)
    assert page.ok and "burns until" in page.markdown
    assert not gone.ok and gone.status == 404
    assert not missing.ok and ".nothing" in missing.error


@pytest.mark.browser
async def test_private_addresses_are_refused_everywhere(pages):
    """Names ending in .test lead to the test server; "secret" and "localhost" stand for private ones."""
    async def look_up(host, port):
        if host == "unknown.test":
            raise OSError("no such name")
        return ["127.0.0.2" if host in ("localhost", "secret.test") else "127.0.0.1"]

    port = pages.rsplit(":", 1)[1]
    browser = await b.Browser("PageLamp", proxy=b.PublicProxy(look_up, lambda address: address == "127.0.0.2")).start()
    try:
        async with browser.tab() as tab:
            answer = await tab.open(f"http://shop.test:{port}/late", 15)
            assert answer.status == 200 and "burns until" in await tab.run("document.body.innerText")
            for script in (
                    f"fetch('http://secret.test:{port}/late', {{mode: 'no-cors'}}).then(() => 'came', () => 'refused')",
                    f"new Promise(done => {{ const s = new WebSocket('ws://secret.test:{port}/');"
                    " s.onopen = () => done('came'); s.onerror = () => done('refused') })"):
                assert await tab.run(script) == "refused"
        for address in (f"http://secret.test:{port}/late", f"https://secret.test:{port}/late", f"http://shop.test:{port}/to-private"):
            async with browser.tab() as tab:
                with pytest.raises(b.PrivateAddress):
                    await tab.open(address, 15)
        async with browser.tab() as tab:
            with pytest.raises(b.BrowserError, match="could not find the host unknown.test"):
                await tab.open("https://unknown.test/", 15)
    finally:
        await browser.close()


@pytest.mark.browser
async def test_reader_refuses_private_pages_in_the_browser(pages, monkeypatch):
    async def not_private(*_args):
        return False

    monkeypatch.setattr(core, "is_private_host", not_private)  # as when a name leads elsewhere after the check
    async with Reader(Settings(per_host_delay=0, respect_robots=False)) as r:
        page = await r.read(pages + "/late", mode="browser")
        picture, error = await r.screenshot(pages + "/late")
    assert not page.ok and page.mode == "blocked" and page.error == PRIVATE_ERROR
    assert picture is None and error == PRIVATE_ERROR


@pytest.mark.browser
async def test_a_browser_that_ended_is_started_again(pages):
    async with Reader(OPEN) as r:
        assert (await r.read(pages + "/late", mode="browser")).ok
        await r._browser._stop()
        await asyncio.sleep(0.2)
        assert (await r.read(pages + "/alert", mode="browser")).ok


_KILLED = """
import asyncio, sys, tempfile
from pagelamp import browser as b
made = []
real = tempfile.mkdtemp
tempfile.mkdtemp = lambda *a, **k: made.append(real(*a, **k)) or made[-1]
async def main():
    await b.Browser("PageLamp").start()
    print(made[-1], flush=True)
    await asyncio.sleep(60)
asyncio.run(main())
"""


@pytest.mark.browser
@pytest.mark.skipif(os.name == "nt", reason="uses ps")
def test_nothing_is_left_when_pagelamp_is_killed():
    main = subprocess.Popen([sys.executable, "-c", _KILLED], stdout=subprocess.PIPE, encoding="utf-8")
    profile = main.stdout.readline().strip()
    assert os.path.isdir(profile)
    main.kill()
    main.wait()
    for _ in range(100):
        running = profile in subprocess.run(["ps", "-eo", "args"], capture_output=True, encoding="utf-8").stdout
        if not running and not os.path.isdir(profile):
            break
        time.sleep(0.1)
    assert not running and not os.path.isdir(profile)


@pytest.mark.skipif(os.name == "nt", reason="Chrome makes no such folder there")
def test_the_folder_that_chrome_keeps_outside_its_profile_goes_too(tmp_path):
    profile, lock = tmp_path / "profile", tmp_path / "org.chromium.Chromium.x"
    profile.mkdir()
    lock.mkdir()
    for name in ("SingletonSocket", "SingletonCookie"):
        (lock / name).write_text("")
        (profile / name).symlink_to(lock / name)
    keeper = subprocess.Popen([sys.executable, "-c", b._KEEPER, str(profile), sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.PIPE)
    keeper.communicate(timeout=20)
    assert not lock.exists() and not profile.exists()


async def test_no_browser_on_this_computer(monkeypatch):
    monkeypatch.delenv("PAGELAMP_BROWSER", raising=False)
    monkeypatch.setattr(b, "find_browser", lambda: None)
    async with Reader(Settings(per_host_delay=0, respect_robots=False, allow_private_hosts=True)) as r:
        page = await r.read("http://127.0.0.1:9/", mode="browser")
    assert not page.ok and page.error == NO_BROWSER and "pagelamp setup" in page.error


def test_where_browsers_are_looked_for(monkeypatch, tmp_path):
    monkeypatch.delenv("PAGELAMP_BROWSER", raising=False)
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setattr(b, "cache_folder", lambda: tmp_path / "pagelamp")
    monkeypatch.setattr(b, "_installed", lambda: ["/apps/chrome"])
    assert b.find_browser() == "/apps/chrome"
    for version in ("99.0.1", "159.0.2"):  # not in the order of the letters
        program = tmp_path / "pagelamp" / f"chrome-headless-shell-{version}" / "x" / f"chrome-headless-shell{END}"
        program.parent.mkdir(parents=True)
        program.write_text("", encoding="utf-8")
    assert b.find_browser() == str(program)
    monkeypatch.setenv("PAGELAMP_BROWSER", str(tmp_path / "none"))
    assert b.find_browser() is None


def test_setup_downloads_a_browser(monkeypatch, tmp_path):
    monkeypatch.setattr(b, "cache_folder", lambda: tmp_path / "pagelamp")
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        item = zipfile.ZipInfo(f"chrome-headless-shell-x/chrome-headless-shell{END}")
        item.external_attr = 0o755 << 16
        z.writestr(item, "program")
        z.writestr("chrome-headless-shell-x/locales/en-US.pak", "words")
        z.writestr("chrome-headless-shell-x/locales/de.pak", "words")
    (tmp_path / "pagelamp" / "chrome-headless-shell-1.0" / "x").mkdir(parents=True)

    def answer(request):
        if request.url.host == "files.test":
            return httpx.Response(200, content=packed.getvalue())
        one = {"platform": b._platform(), "url": "https://files.test/x.zip"}
        return httpx.Response(200, content=json.dumps(
            {"channels": {"Stable": {"version": "159.0.1", "downloads": {"chrome-headless-shell": [one]}}}}))

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: client(transport=httpx.MockTransport(answer), **k))
    program = b.download()
    assert os.path.isfile(program) and os.access(program, os.X_OK) and "159.0.1" in program
    assert [p.name for p in (tmp_path / "pagelamp").iterdir()] == ["chrome-headless-shell-159.0.1"]
    assert [p.name for p in (tmp_path / "pagelamp").rglob("*.pak")] == ["en-US.pak"]


@pytest.mark.browser
async def test_waits_for_a_page_that_is_still_empty(pages):
    async with Reader(OPEN) as r:
        assert "# Later" in (await r.read(pages + "/later", mode="browser")).markdown
        start = time.monotonic()
        assert "# Polls" in (await r.read(pages + "/polls", mode="browser")).markdown
        assert time.monotonic() - start < b.SETTLE_MOST - 1, "waited for requests that never end"


@pytest.mark.browser
def test_nothing_is_left_when_the_reader_was_not_closed(tmp_path):
    script = ("import asyncio\nfrom pagelamp.browser import Browser\n"
              "async def main():\n    global browser\n    browser = await Browser('x').start()\n    print(browser._keeper.args[5])\n"
              "asyncio.run(main())\n")
    done = subprocess.run([sys.executable, "-W", "ignore", "-c", script], capture_output=True, text=True, timeout=60)
    profile = done.stdout.strip()
    assert profile, done.stderr
    end = time.monotonic() + 15
    while os.path.exists(profile) and time.monotonic() < end:
        time.sleep(0.1)
    assert not os.path.exists(profile)


def test_the_folder_goes_when_a_part_of_the_browser_ends_late(tmp_path):
    profile = tmp_path / "profile"
    (profile / "part").mkdir(parents=True)
    late = ("import os, sys, time\nos.chdir(sys.argv[1])\nheld = open('part/held', 'w')\nos.name == 'nt' or os.chmod('part', 0o500)\n"
            "open('ready', 'w').close()\nos.chdir(os.path.expanduser('~'))\ntime.sleep(1.5)\nos.name == 'nt' or os.chmod(sys.argv[1] + '/part', 0o700)\n")
    program = f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', {late!r}, sys.argv[1]])\ntime.sleep(60)\n"
    keeper = subprocess.Popen([sys.executable, "-I", "-S", "-c", b._KEEPER, str(profile), sys.executable, "-c", program, str(profile)],
                              stdin=subprocess.PIPE)
    end = time.monotonic() + 20
    while not (profile / "ready").exists() and time.monotonic() < end:
        time.sleep(0.02)
    assert (profile / "ready").exists()
    keeper.stdin.close()
    keeper.wait(20)
    assert not profile.exists()


async def test_a_program_that_is_no_browser_fails_at_once(monkeypatch, tmp_path):
    monkeypatch.setenv("PAGELAMP_BROWSER", sys.executable)
    start = time.monotonic()
    with pytest.raises(b.BrowserError, match="did not start"):
        await b.Browser("x").start()
    assert time.monotonic() - start < 10
    monkeypatch.setenv("PAGELAMP_BROWSER", str(tmp_path / "none"))
    async with Reader(OPEN) as r:
        assert "PAGELAMP_BROWSER" in (await r.read("https://example.com/", mode="browser")).error


async def test_text_the_page_only_loads_further_down_is_read(pages):
    async with Reader(OPEN) as r:
        page = await r.read(pages + "/grows", mode="browser")
    assert "The first part ends." in page.markdown and "The second part of the list came." in page.markdown
    assert page.url.endswith("/grows")


async def test_a_list_that_listens_for_scrolling_goes_on(pages):
    async with Reader(OPEN) as r:
        page = await r.read(pages + "/scrolls", mode="browser")
    assert "The first part ends." in page.markdown and "More came down there." in page.markdown


async def test_text_that_failing_scripts_took_away_is_read_as_the_site_sent_it(pages):
    async with Reader(OPEN) as r:
        page = await r.read(pages + "/breaks", mode="browser")
    assert page.ok and page.mode == "browser" and "The lamp is filled with oil" in page.markdown


async def test_a_question_for_humans_is_named(pages):
    async with Reader(OPEN) as r:
        page = await r.read(pages + "/asks", mode="browser")
    assert not page.ok and "human check" in page.error


async def test_the_window_is_put_back_before_the_page_is_read(pages):
    browser = await b.Browser("PageLamp").start()
    try:
        async with browser.tab() as tab:
            await tab.open(pages + "/window", 20)
            assert await tab.run("size.textContent") == "resized" and await tab.run("innerHeight") < 2000
    finally:
        await browser.close()
