"""Open pages in Chrome without a window.

Chrome, Chromium, Edge or Brave is on most computers already, so PageLamp uses that one: with
a profile of its own that is deleted afterwards, never the user's. Where there is none,
`pagelamp setup` downloads Google's small headless Chrome once. PageLamp talks to it over the
DevTools protocol.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

VERSIONS = "https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions-with-downloads.json"
START_SECONDS = 30
QUIET = 0.5  # seconds without a request after which a page counts as finished
SETTLE_LEAST, SETTLE_MOST = 1.0, 6.0  # seconds after the load event, for what scripts still add
SETTLE_EMPTY = 2.5  # the least for a page with fewer than FEW letters: its scripts may only be starting
FEW = 200
TALLEST = 30_000  # pixels of a page shown at once, so that what loads "on scrolling" loads
MOST_PIXELS = 100_000  # the height of a picture
MAX_MESSAGE = 400_000_000


NO_BROWSER = "this page needs a browser and no Chrome was found; run `pagelamp setup` once"


class NoBrowser(Exception):
    """There is no browser to use."""


class BrowserError(Exception):
    """The browser could not open the page; the text says why."""


class PrivateAddress(BrowserError):
    """The page, or a redirect from it, is on a private network."""


# ---- which browser ----

def cache_folder() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library/Caches"
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "pagelamp"


def _newest(folder: Path, *patterns: str) -> list[str]:
    def number(path: Path) -> list[int]:
        return [int(n) for n in re.findall(r"\d+", str(path.relative_to(folder)))]

    return [str(p) for pattern in patterns for p in sorted(folder.glob(pattern), key=number, reverse=True) if p.is_file()]


def _downloaded() -> list[str]:
    """Headless Chrome that `pagelamp setup` or Playwright put on this computer."""
    end = ".exe" if os.name == "nt" else ""
    found = _newest(cache_folder(), f"chrome-headless-shell-*/*/chrome-headless-shell{end}")
    playwright = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    for folder in filter(None, (playwright, cache_folder().parent / "ms-playwright")):
        found += _newest(Path(folder), f"chromium_headless_shell-*/*/chrome-headless-shell{end}", f"chromium_headless_shell-*/*/headless_shell{end}",
                         f"chromium-*/*/chrome{end}")
    return found


def _installed() -> list[str]:
    """The browsers of this computer that speak the DevTools protocol."""
    if sys.platform == "darwin":
        names = ("Google Chrome", "Chromium", "Microsoft Edge", "Brave Browser", "Google Chrome Beta", "Google Chrome Canary")
        paths = [root / f"{name}.app/Contents/MacOS/{name}" for name in names for root in (Path("/Applications"), Path.home() / "Applications")]
    elif os.name == "nt":
        roots = [os.environ.get(key) for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        ends = (r"Google\Chrome\Application\chrome.exe", r"Chromium\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe",
                r"BraveSoftware\Brave-Browser\Application\brave.exe")
        paths = [Path(root) / end for end in ends for root in roots if root]
    else:
        names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "microsoft-edge-stable", "brave-browser")
        paths = [Path(p) for p in map(shutil.which, names) if p]
    return [str(p) for p in paths if p.is_file()]


def find_browser() -> str | None:
    """The program to start. PAGELAMP_BROWSER names another one."""
    own = os.environ.get("PAGELAMP_BROWSER")
    if own:
        return own if os.path.isfile(own) else shutil.which(own)
    return next(iter([*_downloaded(), *_installed()]), None)


def missing() -> str:
    """Why there is no browser, for the user."""
    own = os.environ.get("PAGELAMP_BROWSER")
    if own:
        return f"this page needs a browser, and PAGELAMP_BROWSER names a program that is not there: {own}"
    return NO_BROWSER


def _platform() -> str:
    import platform

    arm = platform.machine().lower() in ("arm64", "aarch64")
    if sys.platform == "darwin":
        return "mac-arm64" if arm else "mac-x64"
    if os.name == "nt":
        return "win64" if sys.maxsize > 2 ** 32 else "win32"
    return "linux-arm64" if arm else "linux64"


def download(tell=lambda text: None) -> str:
    """Fetch Google's headless Chrome (about 110 MB, 160 to 245 MB on disk) and return its path."""
    import zipfile

    import httpx

    with httpx.Client(follow_redirects=True, timeout=60) as client:
        stable = client.get(VERSIONS).raise_for_status().json()["channels"]["Stable"]
        kind = _platform()
        url = next((d["url"] for d in stable["downloads"]["chrome-headless-shell"] if d["platform"] == kind), None)
        if url is None:
            raise NoBrowser(f"Google has no headless Chrome for {kind}; install Chrome or Chromium instead")
        root = cache_folder()
        root.mkdir(parents=True, exist_ok=True)
        for left in root.glob("download-*"):  # of a setup that was killed; one that still runs is younger
            if time.time() - left.stat().st_mtime > 3600:
                shutil.rmtree(left, ignore_errors=True)
        target = root / f"chrome-headless-shell-{stable['version']}"
        work = Path(tempfile.mkdtemp(prefix="download-", dir=root))
        try:
            with client.stream("GET", url) as answer, open(work / "browser.zip", "wb") as out:
                answer.raise_for_status()
                total, got, told = int(answer.headers.get("content-length") or 0), 0, 0
                for chunk in answer.iter_bytes(1 << 20):
                    out.write(chunk)
                    got += len(chunk)
                    if total and got * 10 // total > told:
                        told = got * 10 // total
                        tell(f"  {told * 10}% of {total // 1_000_000} MB")
            with zipfile.ZipFile(work / "browser.zip") as packed:
                for item in packed.infolist():
                    if "/locales/" in item.filename and not item.filename.endswith("en-US.pak"):
                        continue  # 50 MB of words for menus that nobody sees
                    path = packed.extract(item, work / "files")
                    if item.external_attr >> 16 & 0o111 and not item.is_dir():
                        os.chmod(path, 0o755)
            shutil.rmtree(target, ignore_errors=True)
            os.replace(work / "files", target)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    for old in root.glob("chrome-headless-shell-*"):
        if old != target:
            shutil.rmtree(old, ignore_errors=True)
    found = _downloaded()
    if not found:
        raise NoBrowser("the download did not contain a browser")
    return found[0]


# ---- only public addresses ----

class PublicProxy:
    """The one way out for the browser when private addresses are not allowed.

    Every connection of a page goes through here: redirects, frames, scripts, workers, sockets.
    The address is looked up and checked here, and the connection goes to the address that was
    checked, so a name whose answer changes in between cannot lead to a private one."""

    def __init__(self, addresses, is_private) -> None:
        self._addresses, self._is_private = addresses, is_private
        self._server = None
        self._open: set[asyncio.Task] = set()
        self.trouble: dict[str, str] = {}  # host -> "private", "unknown" or "closed"

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0, limit=1 << 17)
        return self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
        for task in list(self._open):
            task.cancel()

    async def _handle(self, reader, writer) -> None:
        task = asyncio.current_task()
        self._open.add(task)
        out = None
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
            line, _, rest = head.partition(b"\r\n")
            method, target, version = line.decode("latin-1").split(" ", 2)
            tunnel = method == "CONNECT"
            parts = urlsplit("//" + target if tunnel else target)
            host = parts.hostname or ""
            port = parts.port or 80
            connected = await self._connect(host, port)
            if connected is None:
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n" if tunnel else b"")
                await writer.drain()
                return
            source, out = connected
            if tunnel:
                writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
            else:
                path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
                kept = [h for h in rest.split(b"\r\n") if h and h.split(b":")[0].strip().lower() not in (b"proxy-connection", b"connection")]
                out.write(b"\r\n".join([f"{method} {path} {version}".encode("latin-1"), *kept, b"Connection: close", b"", b""]))
            await asyncio.gather(self._pipe(reader, out), self._pipe(source, writer))
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            pass
        finally:
            self._open.discard(task)
            for end in (writer, out):
                if end is not None:
                    end.close()

    async def _connect(self, host: str, port: int):
        try:
            found = await self._addresses(host, port)
        except (OSError, UnicodeError):
            found = []
        if not found:
            self.trouble[host] = "unknown"
            return None
        if any(self._is_private(a) for a in found):
            self.trouble[host] = "private"
            return None
        for address in found:
            try:
                return await asyncio.wait_for(asyncio.open_connection(address, port), 15)
            except (OSError, asyncio.TimeoutError):
                continue
        self.trouble[host] = "closed"
        return None

    @staticmethod
    async def _pipe(source, target) -> None:
        try:
            while data := await source.read(1 << 16):
                target.write(data)
                await target.drain()
            if target.can_write_eof():
                target.write_eof()
        except (OSError, RuntimeError):
            target.close()


# ---- the browser ----

# Runs beside PageLamp and ends the browser when PageLamp ends, also when it was killed.
_KEEPER = """
import os, shutil, subprocess, sys, threading, time
profile, *command = sys.argv[1:]
browser = None
def watch():
    browser.wait()
    note()
def note():
    try:
        open(profile + "/ended", "w").close()
    except OSError:
        pass
with open(profile + "/said.txt", "w") as said:
    try:
        browser = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=said)
    except OSError as e:
        said.write(str(e))
if browser:
    threading.Thread(target=watch, daemon=True).start()
else:
    note()
try:
    sys.stdin.buffer.read()
finally:
    try:
        lock = os.path.dirname(os.readlink(profile + "/SingletonSocket"))  # a folder of Chrome's own, outside the profile
    except OSError:
        lock = ""
    if browser:
        browser.terminate()
        try:
            browser.wait(5)
        except subprocess.TimeoutExpired:
            browser.kill()
            browser.wait()
    if lock:
        for name in ("SingletonSocket", "SingletonCookie"):
            try:
                os.unlink(os.path.join(lock, name))
            except OSError:
                pass
        try:
            os.rmdir(lock)  # only when nothing else is in it
        except OSError:
            pass
    for _ in range(40):  # Chrome's other processes end a moment later, and Windows keeps a folder while a file in it is open
        shutil.rmtree(profile, ignore_errors=True)
        if not os.path.exists(profile):
            break
        time.sleep(0.1)
"""


def _profile(program: str) -> str:
    """A new folder for the browser's files. A snap has its own /tmp and may write only below ~/snap."""
    name = Path(program).name.replace("-browser", "")
    if sys.platform.startswith("linux") and ("/snap/" in program or Path("/snap/bin", name).exists()):
        root = Path.home() / "snap" / name / "common"
        try:
            root.mkdir(parents=True, exist_ok=True)
            return tempfile.mkdtemp(prefix="pagelamp-", dir=root)
        except OSError:
            pass
    return tempfile.mkdtemp(prefix="pagelamp-")


_FLAGS = [
    "--remote-debugging-port=0", "--no-first-run", "--no-default-browser-check", "--mute-audio", "--hide-scrollbars",
    "--disable-background-networking", "--disable-component-update", "--disable-default-apps", "--disable-extensions",
    "--disable-sync", "--disable-gpu", "--disable-breakpad", "--disable-dev-shm-usage", "--metrics-recording-only",
    "--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider,GlobalMediaControls",
    "--accept-lang=en-US,en", "--password-store=basic", "--use-mock-keychain",  # never asks for the user's keychain
    "--renderer-process-limit=2", "--window-size=1280,900",
]


@dataclass
class Answer:
    """What the site answered to the last request for the page itself."""
    status: int | None = None
    url: str = ""
    kind: str = ""  # its MIME type


class Browser:
    def __init__(self, user_agent: str, *, pictures: bool = False, proxy: PublicProxy | None = None) -> None:
        self._user_agent, self._pictures, self.proxy = user_agent, pictures, proxy
        self._keeper = self._session = self._socket = self._reading = None
        self._answers: dict[int, asyncio.Future] = {}
        self._tabs: dict[str, Tab] = {}
        self._last = 0

    @property
    def alive(self) -> bool:
        return self._socket is not None and not self._socket.closed

    async def start(self) -> "Browser":
        program = find_browser()
        if program is None:
            raise NoBrowser("no browser found")
        flags = [*_FLAGS, f"--user-agent={self._user_agent}"]
        flags.append("--headless" if "headless" in Path(program).name else "--headless=new")
        if not self._pictures:
            flags.append("--blink-settings=imagesEnabled=false")
        if self.proxy is not None:
            port = await self.proxy.start()
            flags += [f"--proxy-server=127.0.0.1:{port}", "--proxy-bypass-list=<-loopback>",
                      "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
        try:
            root = sys.platform.startswith("linux") and os.geteuid() == 0  # Chrome has no sandbox for root
            address, said = await self._launch(program, [*flags, "--no-sandbox"] if root else flags)
            if address is None and not root and "sandbox" in said.lower():
                address, said = await self._launch(program, [*flags, "--no-sandbox"])  # some Linux systems forbid it
            if address is None:
                raise BrowserError(f"the browser did not start ({program}): {_last_line(said)}")
            import aiohttp

            self._session = aiohttp.ClientSession(trust_env=False)
            self._socket = await self._session.ws_connect(address, max_msg_size=MAX_MESSAGE, compress=0, autoping=True)
        except BaseException:
            await self.close()
            raise
        self._reading = asyncio.create_task(self._read())
        return self

    async def _launch(self, program: str, flags: list[str]) -> tuple[str | None, str]:
        """Start it and wait for its address; else what it said."""
        await self._stop()
        profile = _profile(program)
        more = {"creationflags": 0x08000200} if os.name == "nt" else {"start_new_session": True}  # Ctrl-C is for PageLamp
        # Not asyncio's own subprocess: that one kills the keeper when the loop ends, and the browser would stay.
        self._keeper = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", _KEEPER, profile, program, *flags, f"--user-data-dir={profile}", "about:blank"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **more)
        told, said = Path(profile) / "DevToolsActivePort", Path(profile) / "said.txt"
        end = time.monotonic() + START_SECONDS
        words, ended = "", False
        while time.monotonic() < end:
            try:
                port, path = told.read_text().split()
                return f"ws://127.0.0.1:{port}{path}", ""
            except (OSError, ValueError):
                pass
            try:
                words = said.read_text(errors="replace")
            except OSError:
                words = ""
            if listens := re.search(r"DevTools listening on (ws://127\.0\.0\.1:\d+/\S+)\s", words):
                return listens.group(1), ""
            if re.search(r"No usable sandbox|sandbox.{0,60}(?:FATAL|not permitted|failed)|error while loading shared|cannot open shared", words, re.I | re.S):
                break
            if ended or self._keeper.poll() is not None:
                break
            ended = Path(profile, "ended").exists()  # one more look at what it said
            await asyncio.sleep(0.03)
        await self._stop()
        return None, words or ("it ended at once" if ended else "it gave no address")

    async def _stop(self) -> None:
        keeper, self._keeper = self._keeper, None
        if keeper is None:
            return
        try:
            keeper.stdin.close()
        except OSError:
            pass
        end = time.monotonic() + 10
        while keeper.poll() is None:
            if time.monotonic() > end:
                keeper.kill()
            await asyncio.sleep(0.02)

    async def close(self) -> None:
        if self._reading is not None:
            self._reading.cancel()
        for thing in (self._socket, self._session):
            if thing is not None:
                try:
                    await asyncio.wait_for(thing.close(), 3)
                except Exception:
                    pass
        self._socket = self._session = self._reading = None
        self._fail("the browser was closed")
        await self._stop()
        if self.proxy is not None:
            await self.proxy.close()

    def _fail(self, why: str) -> None:
        for answer in self._answers.values():
            if not answer.done():
                answer.set_exception(BrowserError(why))
                answer.exception()  # nobody may be waiting any more
        self._answers.clear()

    async def _read(self) -> None:
        async for message in self._socket:
            try:
                said = json.loads(message.data)
            except (TypeError, ValueError):
                continue
            if "id" in said:
                answer = self._answers.pop(said["id"], None)
                if answer is not None and not answer.done():
                    if "error" in said:
                        answer.set_exception(BrowserError(said["error"].get("message") or "the browser refused"))
                    else:
                        answer.set_result(said.get("result") or {})
            elif said.get("sessionId") in self._tabs:
                self._tabs[said["sessionId"]]._heard(said["method"], said.get("params") or {})
        self._fail("the browser stopped")

    async def call(self, method: str, params: dict | None = None, session: str | None = None, timeout: float = 30) -> dict:
        if not self.alive:
            raise BrowserError("the browser stopped")
        self._last += 1
        number = self._last
        answer = self._answers[number] = asyncio.get_running_loop().create_future()
        message = {"id": number, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        await self._socket.send_str(json.dumps(message))
        try:
            return await asyncio.wait_for(answer, timeout)
        except asyncio.TimeoutError:
            raise BrowserError("the page did not answer in time") from None
        finally:
            self._answers.pop(number, None)

    @asynccontextmanager
    async def tab(self):
        """A page of its own, without the cookies of another."""
        context = (await self.call("Target.createBrowserContext", {"disposeOnDetach": True}))["browserContextId"]
        try:
            target = (await self.call("Target.createTarget", {"url": "about:blank", "browserContextId": context}))["targetId"]
            session = (await self.call("Target.attachToTarget", {"targetId": target, "flatten": True}))["sessionId"]
            tab = self._tabs[session] = Tab(self, session)
            try:
                await self.call("Browser.setDownloadBehavior", {"behavior": "deny", "browserContextId": context})
                for part in ("Page", "Network", "Runtime"):
                    await tab.call(f"{part}.enable")
                yield tab
            finally:
                self._tabs.pop(session, None)
        finally:
            if self.alive:
                try:
                    await self.call("Target.disposeBrowserContext", {"browserContextId": context}, timeout=5)
                except BrowserError:
                    pass


_REJECT = r"""(() => {
  const no = /^(?:(?:reject|decline|refuse) all|alle ablehnen|tout refuser|rechazar todo|rifiuta tutto|rejeitar tudo|recusar tudo|alles afwijzen|odrzuć wszystko|すべて拒否|全部拒绝|全部拒絕)$/i;
  const button = [...document.querySelectorAll('button, input[type=submit], [role=button]')]
    .find(b => no.test((b.innerText || b.value || b.getAttribute('aria-label') || '').trim()));
  if (button) button.click();
  return !!button;
})()"""


class Tab:
    def __init__(self, browser: Browser, session: str) -> None:
        self._browser, self._session = browser, session
        self.answer = Answer()
        self._frame = self._at = ""  # the page's own frame, and the address it went to last
        self._document = ""  # the request that brought the page
        self._loaded = asyncio.Event()
        self._asked: dict[str, bool] = {}  # requests without an answer yet
        self._quiet_since = time.monotonic()
        self._gone = ""  # why a page that was opened by a script did not come
        self._tasks: set = set()

    async def call(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        return await self._browser.call(method, params, self._session, timeout)

    def _heard(self, method: str, what: dict) -> None:
        if method == "Network.requestWillBeSent":
            if what.get("type") == "Document" and what.get("frameId") == self._frame:
                self._at, self._document = what["request"]["url"], what["requestId"]
            if what.get("type") not in ("EventSource", "Media", "Ping", "Prefetch"):
                self._asked[what["requestId"]] = True
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            if self._asked.pop(what["requestId"], None):
                self._quiet_since = time.monotonic()
        elif method == "Network.responseReceived":
            got = what["response"]
            if what.get("type") == "Document" and what.get("frameId") == self._frame:
                self.answer = Answer(int(got.get("status") or 0) or None, got.get("url", ""), (got.get("mimeType") or "").lower())
        elif method == "Page.loadEventFired":
            self._loaded.set()
        elif method == "Page.frameNavigated" and not what["frame"].get("parentId"):
            self._loaded.clear()  # its own load event follows
            self._gone = what["frame"].get("unreachableUrl") or ""
        elif method == "Page.downloadWillBegin":
            self._loaded.set()
        elif method == "Page.javascriptDialogOpening":
            task = asyncio.ensure_future(self._accept())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif method == "Inspector.targetCrashed":
            self._browser._fail("the page crashed the browser")

    async def _accept(self) -> None:
        try:
            await self.call("Page.handleJavaScriptDialog", {"accept": True})
        except BrowserError:
            pass

    async def open(self, url: str, timeout: float) -> Answer:
        """Go to a page and wait until it has loaded and its scripts have come to rest."""
        end = time.monotonic() + timeout
        self._frame = (await self.call("Page.getFrameTree"))["frameTree"]["frame"]["id"]
        self._loaded.clear()
        went = await self.call("Page.navigate", {"url": url}, timeout=timeout)
        if went.get("errorText"):
            raise self._trouble(went["errorText"], url)
        if went.get("isDownload"):
            raise BrowserError("this address is a file")
        return await self._come_to_rest(url, end)

    async def decline(self, timeout: float) -> bool:
        """Press "Reject all" on a page that asks about cookies before it lets the reader through.
        True when the site then went on to another page."""
        end = time.monotonic() + timeout
        before = await self.run("location.host")
        if not await self.run(_REJECT):
            return False
        while await self.run("location.host") == before:
            if time.monotonic() >= end:
                return False
            await asyncio.sleep(0.1)
        await self._come_to_rest(self._at, end)
        return True

    async def _come_to_rest(self, url: str, end: float) -> Answer:
        try:
            await asyncio.wait_for(self._loaded.wait(), max(1, end - time.monotonic()))
        except asyncio.TimeoutError:
            if self.answer.status is None:
                raise BrowserError("the site did not answer in time") from None
            return self.answer  # some picture or script never came; the text may well be there
        first = time.monotonic()
        words, same_since, look = -1, first, first
        tall = False
        while time.monotonic() - first < SETTLE_MOST:
            now = time.monotonic()
            if now >= look:
                try:
                    count = await self.run("document.body ? document.body.innerText.length : 0", timeout=5)
                except BrowserError:
                    count = 0  # on its way to another page, or busy
                if count != words:
                    words, same_since = count, now
                look = time.monotonic() + max(0.2, 4 * (time.monotonic() - now))  # long pages take a while to count
                if not tall and words >= FEW and self._loaded.is_set():
                    tall = await self._show_all()
                    first = max(first, time.monotonic() - SETTLE_LEAST / 2)  # and half a second for what that brings
            now = time.monotonic()
            if self._loaded.is_set() and now - first >= SETTLE_LEAST:
                quiet = not self._asked and now - self._quiet_since >= QUIET
                if quiet and (words >= FEW or now - first >= SETTLE_EMPTY):
                    break
                if words >= FEW and now - first >= 2 * SETTLE_LEAST and now - same_since >= SETTLE_LEAST:
                    break  # the text is there; what still loads are advertisements and counters
            await asyncio.sleep(0.05)
        if tall:
            await self._show_window()
        if self._gone:
            raise self._trouble("the page went to an address that cannot be reached", self._gone)
        return self.answer

    async def _show_all(self) -> bool:
        """Make the window as tall as the page. Lists that go on and parts that wait for the reader to
        come down to them load. Scrolling alone would leave out what stands in the middle of a long page."""
        try:
            # Some lists only listen for the scrolling itself
            await self.run("new Promise(done => { const top = scrollY; scrollTo(0, 1e7);"
                           " setTimeout(() => { scrollTo(0, top); done() }, 100) })", timeout=5)
            height = (await self.call("Page.getLayoutMetrics"))["cssContentSize"]["height"]
            await self.call("Emulation.setDeviceMetricsOverride", {
                "width": 0, "height": int(min(height, TALLEST)), "deviceScaleFactor": 0, "mobile": False})
        except (BrowserError, KeyError):
            pass  # on its way to another page
        return True

    async def _show_window(self) -> None:
        try:
            await self.call("Emulation.clearDeviceMetricsOverride")
        except BrowserError:
            pass

    async def sent(self) -> str:
        """The page as the site sent it, before its scripts ran."""
        try:
            got = await self.call("Network.getResponseBody", {"requestId": self._document})
        except BrowserError:
            return ""
        if got.get("base64Encoded"):
            return ""
        return got.get("body") or ""

    def _trouble(self, said: str, url: str) -> BrowserError:
        proxy = self._browser.proxy
        host = urlsplit(self._at or url).hostname or ""  # a redirect can have led somewhere else
        why = proxy.trouble.get(host) if proxy is not None else None
        if why == "private":
            return PrivateAddress("private address")
        if why == "unknown":
            return BrowserError(f"could not find the host {host}")
        if "ERR_NAME_NOT_RESOLVED" in said:
            return BrowserError(f"could not find the host {host}")
        if "ERR_ABORTED" in said:
            return BrowserError("this address is a file")
        if "ERR_CONNECTION" in said or "ERR_TUNNEL" in said or "ERR_EMPTY" in said:
            return BrowserError(f"could not connect to {host}")
        if "ERR_TIMED_OUT" in said:
            return BrowserError("the site did not answer in time")
        return BrowserError(f"the browser could not open the page ({said})")

    async def run(self, script: str, timeout: float = 30):
        """The value of a JavaScript expression in the page."""
        for attempt in (1, 2):
            try:
                said = await self.call("Runtime.evaluate", {"expression": script, "returnByValue": True, "awaitPromise": True}, timeout)
                break
            except BrowserError as e:
                if attempt == 2 or not re.search(r"context|navigated|collected", str(e), re.I):
                    raise
                await asyncio.sleep(0.5)  # the page was just replaced by another
        if "exceptionDetails" in said:
            told = said["exceptionDetails"]
            raise BrowserError(str(told.get("exception", {}).get("description") or told.get("text") or "the script failed").splitlines()[0])
        return said["result"].get("value")

    async def wait_for(self, css: str, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while True:
            if await self.run(f"!!document.querySelector({json.dumps(css)})"):
                return True
            if time.monotonic() >= end:
                return False
            await asyncio.sleep(0.1)

    async def picture(self) -> bytes:
        """A PNG of the whole page."""
        size = (await self.call("Page.getLayoutMetrics"))["cssContentSize"]
        clip = {"x": 0, "y": 0, "width": max(1, size["width"]), "height": min(max(1, size["height"]), MOST_PIXELS), "scale": 1}
        shot = await self.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True, "clip": clip}, timeout=60)
        return base64.b64decode(shot["data"])


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    told = next((line for line in lines if re.search(r"error while loading|FATAL|sandbox", line)), lines[-1] if lines else "")
    return re.sub(r"^\[[^\]]*\]\s*", "", told)[:300]
