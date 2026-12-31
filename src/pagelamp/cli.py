"""Command line: pagelamp read | mcp | serve | setup."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys

from . import __version__
from .core import MODES, Page, Reader, Settings, _normalise


def _utf8_output() -> None:
    """Markdown goes out as UTF-8 everywhere. On Windows, output sent to a file or a pipe
    would otherwise use the system code page and fail on characters outside it."""
    for stream in (sys.stdout, sys.stderr):
        if os.name == "nt" or (getattr(stream, "encoding", "") or "").lower().replace("-", "") != "utf8":
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
            except (AttributeError, ValueError):
                pass


def _be_nice() -> None:
    try:
        os.nice(10)  # give the rest of the machine priority
    except Exception:
        pass


def _positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def _port(text: str) -> int:
    value = _positive(text)
    if value > 65535:
        raise argparse.ArgumentTypeError("must be from 1 to 65535")
    return value


def _settings(args) -> Settings:
    s = Settings(respect_robots=not args.ignore_robots, max_browser_pages=args.max_browser_pages,
                 allow_private_hosts=args.allow_private)
    if args.allow_fake_ip:
        s.allow_fake_ip = True
    if args.user_agent:
        s.user_agent = args.user_agent
    return s


def _hidden_note(p: Page) -> str:
    h = p.hidden or {}
    if not h.get("passages") and not h.get("invisible_chars") and not h.get("notes"):
        return ""
    bits = []
    if h.get("passages") and "lines" not in h:
        n = h["passages"]
        verb = "left out" if h.get("action") == "removed" else "copied"
        count = f"{h['copies']} of {n}" if h.get("copies", n) < n else str(n)
        bits.append(f"{verb} {count} hidden passage{'s' if n != 1 else ''}")
        if h.get("instructions") and h["instructions"] != n:
            k = h["instructions"]
            bits.append(f"{k} matched instruction patterns")
    if h.get("id"):
        if "lines" in h:
            n = h["passages"]
            count = f"{h['copies']} of {n}" if h["copies"] < n else str(n)
            noun = "match" if n == 1 else "matches"
            bits.append(f"copied {count} file {noun}")
        bits.append(f"id {h['id']}")
    if h.get("invisible_chars"):
        bits.append(f"{h['invisible_chars']} invisible characters")
    report = ", ".join(bits)
    notes = " ".join(h.get("notes", []))
    if report and notes:
        report += ". "
    return " · " + report + notes


def _print_hidden(p: Page) -> None:
    h = p.hidden or {}
    for s in h.get("samples", []):
        flag = " [matched instruction patterns]" if s.get("instruction") else ""
        kind = "file match" if "lines" in h else "hidden"
        print(f"pagelamp: {kind} ({s['how']}){flag}: {s['text']}", file=sys.stderr)


def _print_left_out(p: Page) -> None:
    if p.left_out is None and p.mode not in ("http", "browser", "html"):
        print(f"pagelamp: {p.url}: --why lists parts of web pages; pictures are left out of files, and "
              "headers and footers out of Word and PowerPoint files", file=sys.stderr)
        return
    parts = p.left_out or []
    if not parts:
        print(f"pagelamp: {p.url}: nothing was left out", file=sys.stderr)
        return
    print(f"pagelamp: {p.url}: {len(parts)} part(s) of the page are not in the text:", file=sys.stderr)
    for part in parts[:30]:
        where = f" {part['where']}" if part["where"] else ""
        text = f": {part['text']}" if part["text"] else ""
        print(f"  {part['chars']:>7} characters, {part['reason']}{where}{text}", file=sys.stderr)
    if len(parts) > 30:
        print(f"  and {len(parts) - 30} smaller ones (--json lists them all)", file=sys.stderr)
    print("pagelamp: --keep WORD keeps the parts with that word in their line, e.g. --keep footer", file=sys.stderr)
    if any(part["reason"] == "hidden" for part in parts):
        print("pagelamp: --keep-hidden keeps the hidden ones", file=sys.stderr)


async def _read(args) -> int:
    async with Reader(_settings(args)) as reader:
        args.urls = _files_of(args.urls)
        files = {u for u in args.urls if _is_local_file(u)}
        missing = {u for u in args.urls if u not in files and _looks_like_missing_file(u)}
        web = [u for u in args.urls if u not in files and u not in missing]
        fetched = await reader.read_many(web, mode=args.mode, raw=args.full_page,
                                         max_chars=args.max_chars, timeout=args.timeout,
                                         start=args.start, selector=args.selector,
                                         wait_for=args.wait_for, section=args.section, outline=args.outline, question=args.ask, words=args.words,
                                         keep_hidden=args.keep_hidden, drop_hidden=args.drop_hidden,
                                         why=args.why, keep=args.keep, images=args.images) if web else []
        by_url = dict(zip(web, fetched))
        for path in files:
            try:
                if os.path.getsize(path) > MAX_FILE_BYTES:
                    raise ValueError(f"larger than {MAX_FILE_BYTES // 1_000_000} MB")
                data = await asyncio.to_thread(_read_file, path)
            except (OSError, ValueError) as e:
                by_url[path] = Page(url=path, ok=False, mode="file",
                                    error=f"could not open the file: {getattr(e, 'strerror', None) or e}")
                continue
            by_url[path] = await reader.read_bytes(data, os.path.abspath(path),
                                                   raw=args.full_page, max_chars=args.max_chars,
                                                   start=args.start, keep_hidden=args.keep_hidden, drop_hidden=args.drop_hidden,
                                                   section=args.section, outline=args.outline, question=args.ask, words=args.words,
                                                   why=args.why, keep=args.keep, selector=args.selector, images=args.images)
            by_url[path].url = path
        for path in missing:
            by_url[path] = Page(url=path, ok=False, mode="file", error="there is no such file")
        pages = [by_url[u] for u in args.urls]
    failed = 0
    parts = []
    for p in pages:
        if not p.ok and p.sections is not None and not p.start:
            failed += 1
            tip = ". --outline lists the sections" if p.error.startswith("no section") else ""
            print(f"pagelamp: {p.url}: {p.error.replace(' at start=', ' at --start ')}{tip}", file=sys.stderr)
        elif not p.ok:
            failed += 1
            print(f"pagelamp: could not read {p.url}: {p.error}", file=sys.stderr)
            from .report import hint
            if hint(p.url, p.error or ""):
                print(f"pagelamp: {hint(p.url, p.error or '')}", file=sys.stderr)
        if args.json:
            parts.append(json.dumps(p.to_dict(), ensure_ascii=False))
        elif p.ok:
            if p.note:
                print(f"pagelamp: {p.url}: {p.note.replace('ask why=True for', 'add --why for')}", file=sys.stderr)
            if args.why:
                _print_left_out(p)
            if args.show_hidden:
                _print_hidden(p)
            elif (p.hidden or {}).get("id") and (p.hidden or {}).get("action") != "removed":
                n = p.hidden.get("passages", 0)
                what = ("line(s) in this file match" if "lines" in p.hidden
                        else "hidden passage(s) on this page match")
                print(f"pagelamp: {p.url}: {n} {what} AI-instruction wording; copies are at the end"
                      " under the PageLamp label. --show-hidden lists them"
                      + ("" if "lines" in p.hidden else ", --drop-hidden leaves them out") + ".",
                      file=sys.stderr)
            length = f"{p.total_chars or p.chars} chars"
            if p.sections is not None:
                count = sum(1 for s in p.sections if s["number"])
                length = f"outline, {count} heading{'' if count == 1 else 's'}"
                print(f"pagelamp: {p.url}: " + (
                    "add --section with a number or a name to read one part. Lengths are in characters."
                    + (" The list is shortened; --section and --outline together show the headings inside one."
                       if " inside)" in p.markdown else "")
                    if count else "this page has no headings to list; read it without --outline"), file=sys.stderr)
            if p.passages is not None:
                length = f"passages, {p.chars} of {p.total_chars} chars" if p.passages else length
                if p.answered is False:
                    print(f"pagelamp: {p.url}: no passage fits that well, and the page may be about something else; these are the closest passages", file=sys.stderr)
                elif p.answered is None and p.passages and p.chars < p.total_chars:
                    print(f"pagelamp: {p.url}: not sure these passages answer it", file=sys.stderr)
            if p.section:
                length += " · section: " + p.section.replace("--", "- -")
            # A file is named without its folder: that would put the name of the user into the output.
            source = os.path.basename(p.url) if p.url in files else p.url
            head = f"<!-- {source} · {p.mode} · {length}{_hidden_note(p)} -->\n"
            first = next((line for line in p.markdown.split("\n") if line.strip() and not line.startswith(("![", "[!["))), "")
            show_title = p.title and not first.startswith("# ") and not p.section \
                and not (p.mode == "docx" and f"\n# {p.title}\n" in p.markdown)  # its title is its first heading
            parts.append(head + (f"# {p.title}\n\n" if show_title else "") + p.markdown)
    text = ("\n" if args.json else "\n\n---\n\n").join(parts)
    if args.output:
        if failed == len(pages) and not args.json:
            print(f"pagelamp: nothing was read; {args.output} was left as it was", file=sys.stderr)
            return 1
        try:
            parent = os.path.dirname(os.path.abspath(args.output))
            os.makedirs(parent, exist_ok=True)
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except OSError as e:
            print(f"pagelamp: could not write {args.output}: {e.strerror or e}", file=sys.stderr)
            return 1
    elif text:
        sys.stdout.write(text + "\n")
    return 1 if failed == len(pages) else 0


async def _report(args) -> int:
    from .report import issue_url, open_in_browser

    try:
        url = _normalise(args.url)
    except ValueError as e:
        print(f"pagelamp: {args.url}: {e}", file=sys.stderr)
        return 2
    from .report import is_local_address
    if is_local_address(url):
        print(f"pagelamp: {url} is a local or private address, so we could not open it to check. "
              "Please describe the problem at https://github.com/smalllampstudio/pagelamp/issues/new "
              "without the address.", file=sys.stderr)
        return 2
    info = {}
    if not args.no_read:
        print(f"pagelamp: reading {url} once to see what happens ...", file=sys.stderr)
        async with Reader(_settings(args)) as reader:
            page = (await reader.read_many([url], mode=args.mode))[0]
        info = {"ok": page.ok, "used_mode": page.mode, "chars": page.total_chars or page.chars,
                "error": page.error or "", "note": page.note or ""}
        print(f"pagelamp: {'read' if page.ok else 'could not read'}"
              + (f" ({page.mode}, {info['chars']} characters)" if page.ok else f": {page.error}"),
              file=sys.stderr)
    address = issue_url(url, mode=args.mode, **info)
    from urllib.parse import parse_qs, urlsplit
    body = parse_qs(urlsplit(address).query).get("body", [""])[0]
    print("pagelamp: the issue will hold only this (never the page's text):\n"
          + "\n".join("  " + line for line in body.splitlines()), file=sys.stderr)
    if not args.no_open and open_in_browser(address):
        print("pagelamp: opened a new GitHub issue in your browser. Nothing is sent until you "
              "press Submit there.", file=sys.stderr)
    else:
        print("pagelamp: open this link to file it. Nothing is sent until you press Submit:",
              file=sys.stderr)
        print(address)
    return 0


async def _site(args) -> int:
    from pathlib import Path

    from .site import read_site

    out = Path(args.out)
    if out.exists() and not out.is_dir():
        print(f"pagelamp: {out} is a file, not a folder", file=sys.stderr)
        return 1

    def progress(page) -> None:
        mark = "ok " if page.ok else "-- "
        why = page.note if page.ok else page.error
        print(f"{mark}{page.url}" + (f"  ({why})" if why else ""), file=sys.stderr)

    async with Reader(_settings(args)) as reader:
        result = await read_site(reader, args.url, args.max_pages,
                                 use_sitemap=not args.no_sitemap, on_page=progress)
    if not result.pages:
        print("pagelamp: no page could be read", file=sys.stderr)
        return 1
    try:
        out.mkdir(parents=True, exist_ok=True)
        (out / "llms.txt").write_text(result.llms_txt, encoding="utf-8")
        (out / "llms-full.txt").write_text(result.llms_full_txt, encoding="utf-8")
    except OSError as e:
        print(f"pagelamp: could not write to {out}: {e.strerror or e}", file=sys.stderr)
        return 1
    print(f"Read {len(result.pages)} pages ({len(result.failed)} failed). "
          f"Wrote {out / 'llms.txt'} and {out / 'llms-full.txt'}.", file=sys.stderr)
    if result.left:
        print(f"pagelamp: stopped at --max-pages {args.max_pages}; at least {result.left} more pages were found",
              file=sys.stderr)
    return 0


async def _ask(args) -> int:
    from .ask import ask_site

    url, question = args.url, args.question
    if not _looks_like_url(url) and _looks_like_url(question):
        url, question = question, url
    async with Reader(_settings(args)) as reader:
        try:
            found = await ask_site(reader, url, question, args.words.split(","), max_pages=args.max_pages,
                                   max_chars=args.max_chars, mode=args.mode)
        except ValueError as e:
            print(f"pagelamp: {e}", file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(found.to_dict(), ensure_ascii=False))
        return 0 if found.pages else 1
    if found.error or not found.pages:
        print(f"pagelamp: {found.start}: {found.error or 'no page has a word of the question'}", file=sys.stderr)
        return 1
    print("\n\n---\n\n".join(f"<!-- {p.url}{_hidden_note(p)} -->\n# {p.title or p.url}\n\n{p.markdown}" for p in found.pages))
    print(f"pagelamp: read {len(found.read)} of {found.known} known pages", file=sys.stderr)
    if not found.clear or not found.answered:
        print("pagelamp: " + ("no passage fits that well, and the pages may be about something else; these are the closest passages" if found.answered is False
                              else "not sure these passages answer it") + (". Pages that may fit as well:" if found.others else ""), file=sys.stderr)
        for p in found.others:
            print(f"  {p.url}" + (f"  {p.title}" if p.title else ""), file=sys.stderr)
    return 0


async def _watch(args) -> int:
    from pathlib import Path

    from .watch import check

    async with Reader(_settings(args)) as reader:
        changes = await check(reader, args.urls, Path(args.store))
    changed = 0
    for c in changes:
        print(f"{c.status:8} {c.url}" + (f"  ({c.error})" if c.error else ""))
        if c.diff:
            changed += 1
            print(c.diff + "\n")
    return 3 if changed and args.exit_code else 0


async def _map(args) -> int:
    from .site import canonical, folder_of, in_scope, scope_of, sitemap_urls

    async with Reader(_settings(args)) as reader:
        try:
            raw_start = _normalise(args.url)
            start = canonical(raw_start)
        except ValueError as e:
            print(f"pagelamp: {e}", file=sys.stderr)
            return 2
        scope = scope_of(raw_start)
        found = {canonical(u): None for u in await sitemap_urls(reader, start)}
        page = await reader.read(start, max_chars=1000)
        scope = folder_of(raw_start, scope, page.url, [*found, *map(canonical, page.links)])
        for link in page.links:
            found.setdefault(canonical(link), None)
    urls = [u for u in found if args.whole_site or in_scope(u, scope)]
    for u in sorted(urls):
        print(u)
    print(f"{len(urls)} pages", file=sys.stderr)
    return 0 if urls else 1


async def _shot(args) -> int:
    async with Reader(_settings(args)) as reader:
        png, error = await reader.screenshot(args.url, timeout=args.timeout)
    if error:
        print(f"pagelamp: could not take a screenshot of {args.url}: {error}", file=sys.stderr)
        return 1
    try:
        with open(args.output, "wb") as fh:
            fh.write(png)
    except OSError as e:
        print(f"pagelamp: could not write {args.output}: {e.strerror or e}", file=sys.stderr)
        return 1
    print(f"Saved {args.output}", file=sys.stderr)
    return 0


def _setup(always: bool = False) -> int:
    """Make sure there is a browser for pages that need JavaScript: the Chrome on this computer, or a small one to download."""
    from .browser import download, find_browser

    own = os.environ.get("PAGELAMP_BROWSER")
    found = find_browser()
    if own and (always or not found):
        print(f"pagelamp: PAGELAMP_BROWSER names the browser to use: {own}\n"
              + ("" if found else "There is no such program. ") + "Unset it to use a downloaded one.", file=sys.stderr)
        return 1
    if found and not always:
        print(f"PageLamp uses this browser for pages that need JavaScript:\n  {found}\n"
              "It runs without a window and with an empty profile of its own. Nothing to download.")
        return 0
    print("Downloading Google's headless Chrome for pages that need JavaScript (about 110 MB, once)…")
    try:
        print(f"Saved {download(print)}")
    except Exception as e:
        print(f"pagelamp: the download failed: {e}", file=sys.stderr)
        return 1
    return 0


def _setup_ocr(wanted: str) -> int:
    """Fetch what is needed to read scanned PDF pages: one small file for each language."""
    from .pdf import download_ocr, ocr_languages

    for language in filter(None, re.split(r"[+, ]+", wanted)):
        try:
            path = download_ocr(language)
        except Exception as e:
            print(f"pagelamp: could not fetch the text recognition file for {language}: {e}", file=sys.stderr)
            return 1
        print(f"Saved {path} ({path.stat().st_size / 1e6:.0f} MB)")
    print(f"Scanned PDF pages are now read as: {', '.join(ocr_languages())}. Fewer languages read faster and better; "
          "delete the files of those you do not need.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pagelamp",
        description="Read web pages as clean Markdown, locally. "
                    "Shortcut: `pagelamp URL [URL ...]` is the same as `pagelamp read URL ...`.",
    )
    p.add_argument("--version", action="version", version=f"pagelamp {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--ignore-robots", action="store_true",
                        help="skip the robots.txt check (only for sites you run)")
    common.add_argument("--allow-private", action="store_true",
                        help="allow localhost and private network addresses (off by default)")
    common.add_argument("--allow-fake-ip", action="store_true",
                        help="read through a proxy app in fake-IP mode (Clash, Surge); "
                             "the proxy then decides where each name goes")
    common.add_argument("--max-browser-pages", type=_positive, default=2,
                        help="browser pages open at once (default 2)")
    common.add_argument("--user-agent", help="send this User-Agent instead of the default")

    r = sub.add_parser("read", parents=[common], help="print pages as Markdown")
    r.add_argument("urls", nargs="+", metavar="URL_OR_FILE",
                   help="web addresses, or local files (PDF, Word, PowerPoint, Excel, EPUB, HTML, ...)")
    r.add_argument("--mode", choices=MODES, default="auto",
                   help="auto: plain request first, browser only when needed (default)")
    r.add_argument("--full-page", action="store_true", help="keep menus, footers and sidebars")
    r.add_argument("--images", action="store_true", help="keep the pictures of web pages, as ![description](address)")
    r.add_argument("--max-chars", type=_positive, help="cut each page at this many characters")
    r.add_argument("--timeout", type=_positive, default=30, help="seconds per page (default 30, at most 300)")
    r.add_argument("--start", type=int, default=0,
                   help="skip this many characters (with --max-chars, read a long page in pieces)")
    r.add_argument("--selector", help="CSS selector: keep only this part of the page")
    r.add_argument("--outline", action="store_true",
                   help="print the page's headings, numbered and with the length of each section, instead of its text")
    r.add_argument("--section", metavar="NAME_OR_NUMBER",
                   help="only the text under this heading; with --outline, the headings inside it")
    r.add_argument("--ask", metavar="QUESTION",
                   help="only the passages that answer this, in the page's own words (up to --max-chars, 4000 if not given)")
    r.add_argument("--words", metavar="A,B", default="",
                   help="with --ask: other words the answer may use, e.g. refund,\"return policy\"; they help to find it (--words=--flag for a word that starts with a dash)")
    r.add_argument("--why", action="store_true",
                   help="list the parts of the page that were left out, with the reason (on stderr)")
    r.add_argument("--keep", metavar="WORD", action="append", default=[],
                   help="keep the parts that --why lists with this word, e.g. footer; can be repeated")
    r.add_argument("--wait-for", help="browser mode: wait until this CSS selector appears")
    hidden = r.add_mutually_exclusive_group()
    hidden.add_argument("--keep-hidden", action="store_true", help="disable hidden text checks and character cleanup")
    hidden.add_argument("--drop-hidden", action="store_true", help="omit small unstructured hidden HTML matches. File lines stay in place")
    r.add_argument("--show-hidden", action="store_true",
                   help="print matching HTML or file samples to stderr")
    r.add_argument("--json", action="store_true", help="one JSON object per page")
    r.add_argument("-o", "--output", help="write to a file instead of the screen")

    st = sub.add_parser("site", parents=[common],
                        help="read a docs site or section and write llms.txt and llms-full.txt")
    st.add_argument("url", help="a page in the section to read, e.g. https://docs.example.com/guide/")
    st.add_argument("--max-pages", type=_positive, default=50, help="default 50")
    st.add_argument("--out", default=".", help="folder for llms.txt and llms-full.txt (default: here)")
    st.add_argument("--no-sitemap", action="store_true", help="only follow links, ignore sitemap.xml")

    a = sub.add_parser("ask", parents=[common],
                       help="find the pages of a docs or help site that answer a question and print the passages")
    a.add_argument("url", help="where to start, e.g. https://docs.example.com/")
    a.add_argument("question", help='what you want to know, e.g. "How long do refunds take?"')
    a.add_argument("--words", metavar="A,B", default="",
                   help="other words the answer may use, e.g. refund,\"return policy\"; they help to find the page (--words=--flag for a word that starts with a dash)")
    a.add_argument("--max-pages", type=_positive, default=12, help="pages to read at most besides the first (default 12, up to 20)")
    a.add_argument("--max-chars", type=_positive, default=None, help="length of the answer in characters (default 6000)")
    a.add_argument("--mode", choices=MODES, default="auto", help="as for read (default auto)")
    a.add_argument("--json", action="store_true", help="print one JSON object")

    w = sub.add_parser("watch", parents=[common],
                       help="report which pages changed since the last run, with a diff")
    w.add_argument("urls", nargs="+")
    w.add_argument("--store", default=".pagelamp-watch", help="folder for the saved copies")
    w.add_argument("--exit-code", action="store_true", help="exit with 3 when a page changed")

    mp = sub.add_parser("map", parents=[common], help="list a site's pages (sitemap.xml and links), without reading them")
    mp.add_argument("url")
    mp.add_argument("--whole-site", action="store_true", help="not only pages under the URL's folder")

    sh = sub.add_parser("shot", parents=[common], help="save a full-page screenshot (PNG)")
    sh.add_argument("url")
    sh.add_argument("-o", "--output", default="page.png")
    sh.add_argument("--timeout", type=_positive, default=30)

    sub.add_parser("mcp", parents=[common], help="run as an MCP server over stdio")

    s = sub.add_parser("serve", parents=[common], help="run a local HTTP API")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=_port, default=8787)

    st = sub.add_parser("setup", help="check for a browser, and download a small one if there is none; --ocr is for scanned PDFs")
    st.add_argument("--download", action="store_true", help="download it even when Chrome is installed")
    st.add_argument("--ocr", metavar="LANGUAGES", nargs="?", const="eng",
                    help="instead of a browser, fetch what reads scanned PDF pages (about 4 MB, once); "
                         "for other languages than English: --ocr deu or --ocr eng+chi_sim")

    rp = sub.add_parser("report", parents=[common],
                        help="report a page PageLamp read badly: opens a filled-in GitHub issue")
    rp.add_argument("url")
    rp.add_argument("--mode", choices=MODES, default="auto", help="the mode you used (default auto)")
    rp.add_argument("--no-read", action="store_true", help="do not read the page again first")
    rp.add_argument("--no-open", action="store_true", help="only print the issue address")
    return p


MAX_FILE_BYTES = 25_000_000
_FILE_EXT = (".pdf", ".docx", ".pptx", ".xlsx", ".xlsm", ".epub", ".json", ".csv", ".tsv", ".md",
             ".markdown", ".txt", ".rss", ".atom", ".xml", ".html", ".htm", ".xhtml", ".doc", ".ppt", ".xls")


def _read_file(path: str) -> bytes:
    with open(path, "rb") as fh:
        data = fh.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"larger than {MAX_FILE_BYTES // 1_000_000} MB")
    return data


def _is_local_file(arg: str) -> bool:
    """A path to a file, not a bare domain that happens to match a file in this folder."""
    if "://" in arg or not os.path.isfile(arg):
        return False
    return any(sep and sep in arg for sep in (os.sep, os.altsep)) or arg.lower().endswith(_FILE_EXT)


def _looks_like_missing_file(arg: str) -> bool:
    """'notes.html' or './x.pdf' that is not on disk: a mistyped file, not a web address."""
    if "://" in arg:
        return False
    return (arg.startswith((".", "/", "~", "\\")) or (len(arg) > 2 and arg[1] == ":" and arg[2] in "\\/")
            or arg.lower().endswith(_FILE_EXT))


def _looks_like_url(arg: str) -> bool:
    if _is_local_file(arg):
        return True
    return not arg.startswith("-") and ("://" in arg or "." in arg or arg.startswith("localhost"))


COMMANDS = {"read", "site", "ask", "watch", "map", "shot", "mcp", "serve", "setup", "report"}


def _command_at(parser: argparse.ArgumentParser, argv: list[str]) -> int | None:
    """Where a command stands behind the options; in `--section setup report.pdf` it is a value."""
    commands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
    flags = {name for command in commands.values() for action in command._actions if action.nargs == 0 for name in action.option_strings}
    for at, (before, word) in enumerate(zip(["", *argv], argv)):
        if word in COMMANDS and not (before.startswith("-") and "=" not in before and before not in flags):
            return at
    return None


def _files_of(names: list[str]) -> list[str]:
    """The files that `*.pdf` stands for: Windows leaves that to the program."""
    from glob import glob

    return [found for name in names
            for found in ("://" not in name and re.search(r"[*?]", name) and sorted(glob(name)) or [name])]


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    _utf8_output()
    # `pagelamp https://...` is short for `pagelamp read https://...`, also with options in front
    parser = build_parser()
    if argv and _looks_like_url(argv[0]):
        argv.insert(0, "read")
    elif argv and argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version"):
        at = _command_at(parser, argv)
        argv.insert(0, "read" if at is None else argv.pop(at))
    args = parser.parse_args(argv)
    if args.command in ("read", "shot") and args.timeout > 300:
        parser.error("--timeout must be 300 seconds or less")
    if args.command == "read" and args.start < 0:
        parser.error("--start must be 0 or more")
    if args.command == "read" and args.section is not None and not 0 < len(args.section.strip()) <= 500:
        parser.error("--section needs a heading or its number, at most 500 characters")
    if args.command == "read" and args.ask is not None:
        if not 0 < len(args.ask.strip()) <= 1000:
            parser.error("--ask needs a question, at most 1,000 characters")
        if args.outline or args.start:
            parser.error("--ask looks at the whole page and cannot be used with --outline or --start")
    _be_nice()
    if args.command == "read":
        sys.exit(asyncio.run(_read(args)))
    if args.command == "site":
        sys.exit(asyncio.run(_site(args)))
    if args.command == "ask":
        sys.exit(asyncio.run(_ask(args)))
    if args.command == "report":
        sys.exit(asyncio.run(_report(args)))
    if args.command in ("watch", "map", "shot"):
        sys.exit(asyncio.run({"watch": _watch, "map": _map, "shot": _shot}[args.command](args)))
    if args.command == "mcp":
        from .mcp_server import run_stdio
        run_stdio(_settings(args))
    elif args.command == "serve":
        from .http_server import serve
        serve(args.host, args.port, _settings(args))
    elif args.command == "setup":
        sys.exit(_setup_ocr(args.ocr) if args.ocr is not None else _setup(args.download))
