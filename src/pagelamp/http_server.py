"""A small local HTTP API: GET or POST /read returns JSON (or Markdown with format=md)."""
from __future__ import annotations

import asyncio
import json
import sys

from aiohttp import web

from .core import MODES, Reader, Settings, _normalise

LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1", "[::1]"}


class BadRequest(Exception):
    pass


def _int(params: dict, name: str, default: int | None, low: int, high: int) -> int | None:
    value = params.get(name)
    if value is None or value == "":
        return default
    if isinstance(value, bool) or not isinstance(value, (int, str)) \
            or (isinstance(value, str) and not (value.strip().isascii() and value.strip().isdigit())):
        raise BadRequest(f"{name} must be a whole number from {low} to {high}")
    number = int(value)
    if not low <= number <= high:
        raise BadRequest(f"{name} must be a whole number from {low} to {high}")
    return number


def _status_for(page) -> int:
    if page.ok:
        return 200
    if page.sections is not None and not page.start:
        return 404  # the page was read, but has no such section
    if page.mode in ("blocked", "robots"):
        return 403
    if page.mode == "invalid":
        return 400
    if page.status == 429:
        return 429
    return 502


def build_app(settings: Settings | None = None, allowed_hosts: set[str] | None = None) -> web.Application:
    reader = Reader(settings)
    hosts = {h.lower() for h in (allowed_hosts or LOOPBACK_NAMES)}

    @web.middleware
    async def check_host(request: web.Request, handler):
        # A web page in the user's browser could point a name at 127.0.0.1 (DNS
        # rebinding) and call this API; such requests carry a foreign Host header.
        host = (request.host or "").lower()
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        if name not in hosts:
            return web.json_response({"error": "unknown Host header"}, status=403)
        return await handler(request)

    async def read(request: web.Request) -> web.StreamResponse:
        params: dict = dict(request.query)
        if request.method == "POST":
            try:
                body = await request.json()
            except Exception:
                return web.json_response({"error": "body must be valid JSON"}, status=400)
            if not isinstance(body, dict):
                return web.json_response({"error": "body must be a JSON object"}, status=400)
            params.update(body)
        try:
            url = params.get("url")
            if not isinstance(url, str) or not url.strip():
                raise BadRequest("url is required")
            mode = params.get("mode", "auto")
            if mode not in MODES:
                raise BadRequest(f"mode must be one of {', '.join(MODES)}")
            fmt = str(params.get("format", "json")).lower()
            if fmt not in ("json", "md", "markdown"):
                raise BadRequest("format must be json or md")
            full = params.get("full_page", False)
            raw = full is True or str(full).lower() in ("1", "true", "yes")
            max_chars = _int(params, "max_chars", None, 1, 2_000_000)
            timeout = _int(params, "timeout", 30, 1, 120)
            start = _int(params, "start", 0, 0, 100_000_000)
            kh = params.get("keep_hidden", False)
            keep_hidden = kh is True or str(kh).lower() in ("1", "true", "yes")
            drop_hidden = str(params.get("drop_hidden", False)).lower() in ("1", "true", "yes")
            selector = params.get("selector")
            if selector is not None and (not isinstance(selector, str) or len(selector) > 500):
                raise BadRequest("selector must be a CSS selector of at most 500 characters")
            outline = str(params.get("outline", False)).lower() in ("1", "true", "yes")
            why = str(params.get("why", False)).lower() in ("1", "true", "yes")
            images = str(params.get("images", False)).lower() in ("1", "true", "yes")
            keep = params.get("keep") or []
            keep = keep.split(",") if isinstance(keep, str) else keep
            if not isinstance(keep, list) or not all(isinstance(word, str) for word in keep):
                raise BadRequest("keep must be a word or a list of words")
            section = params.get("section")
            if type(section) is int:
                section = str(section)
            if section is not None and (not isinstance(section, str) or len(section) > 500):
                raise BadRequest("section must be a heading or its number, at most 500 characters")
            words = params.get("words") or []
            if not isinstance(words, (str, list)):
                raise BadRequest("words must be a list, or a text with commas")
            question = params.get("question")
            if question is not None and (not isinstance(question, str) or len(question) > 1000):
                raise BadRequest("question must be text of at most 1,000 characters")
        except BadRequest as e:
            return web.json_response({"error": str(e)}, status=400)
        try:
            page = await reader.read(url, mode=mode, raw=raw, max_chars=max_chars, timeout=timeout,
                                     start=start, selector=selector or None,
                                     section=(section or "").strip() or None, outline=outline, question=(question or "").strip() or None, words=words,
                                     keep_hidden=keep_hidden, drop_hidden=drop_hidden, why=why, keep=keep, images=images)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        status = _status_for(page)
        cid = (page.hidden or {}).get("id")
        headers = {"X-PageLamp-Hidden-Id": cid} if cid else {}
        if fmt in ("md", "markdown"):
            if not page.ok:
                return web.Response(text=page.error or "could not read the page", status=status,
                                    content_type="text/plain")
            return web.Response(text=page.markdown, status=status, content_type="text/markdown", headers=headers)
        return web.json_response(page.to_dict(), status=status, headers=headers,
                                 dumps=lambda o: json.dumps(o, ensure_ascii=False))

    async def health(_request):
        return web.json_response({"ok": True, "browser_open": reader.browser_open})

    async def site(request: web.Request) -> web.StreamResponse:
        from .site import read_site

        url = request.query.get("url", "").strip()
        if not url:
            return web.json_response({"error": "url is required"}, status=400)
        which = request.query.get("file", "llms.txt")
        if which not in ("llms.txt", "llms-full.txt"):
            return web.json_response({"error": "file must be llms.txt or llms-full.txt"}, status=400)
        if site_slot.locked():
            return web.json_response({"error": "another site is being read; try again later"}, status=429)
        async with site_slot:
            try:
                url = _normalise(url)
                max_pages = _int(dict(request.query), "max_pages", 30, 1, 50)
                result = await read_site(reader, url, max_pages)
            except (BadRequest, ValueError) as e:
                return web.json_response({"error": str(e)}, status=400)
        if not result.pages:
            first = result.failed[0] if result.failed else None
            error = first.error if first else "no pages could be read"
            return web.Response(text=f"Error: {error}\n", content_type="text/plain",
                                status=_status_for(first) if first else 502)
        text = result.llms_full_txt if which == "llms-full.txt" else result.llms_txt
        return web.Response(text=text, status=200, content_type="text/plain")

    async def ask(request: web.Request) -> web.StreamResponse:
        from .ask import ask_site

        q = request.query
        if not q.get("url", "").strip() or not q.get("question", "").strip():
            return web.json_response({"error": "url and question are required"}, status=400)
        if site_slot.locked():
            return web.json_response({"error": "another site is being read; try again later"}, status=429)
        async with site_slot:
            try:
                found = await ask_site(reader, q["url"], q["question"], q.get("words", "").split(","),
                                       max_pages=_int(dict(q), "max_pages", 12, 1, 20), max_chars=_int(dict(q), "max_chars", None, 1, 200_000))
            except (BadRequest, ValueError) as e:
                return web.json_response({"error": str(e)}, status=400)
        return web.json_response(found.to_dict(), status=_status_for(found.read[0]) if found.read else 502,
                                 dumps=lambda o: json.dumps(o, ensure_ascii=False))

    site_slot = asyncio.Lock()  # one site at a time: a site read can take minutes

    async def cleanup(_app):
        await reader.close()

    app = web.Application(middlewares=[check_host])
    app.router.add_route("GET", "/read", read)
    app.router.add_route("POST", "/read", read)
    app.router.add_get("/health", health)
    app.router.add_get("/site", site)
    app.router.add_get("/ask", ask)
    app.on_cleanup.append(cleanup)
    return app


def serve(host: str = "127.0.0.1", port: int = 8787, settings: Settings | None = None) -> None:
    allowed = set(LOOPBACK_NAMES)
    if host not in LOOPBACK_NAMES:
        allowed.add(host.lower())
        print(f"pagelamp: listening on {host}, which other machines can reach. "
              "There is no login; anyone who can connect can make this machine fetch pages.",
              file=sys.stderr)
    import socket

    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as probe:
        try:
            probe.bind((host, port))
        except OSError as e:
            print(f"pagelamp: cannot listen on {host}:{port} ({e.strerror or e}); "
                  f"try another port with --port", file=sys.stderr)
            sys.exit(1)
    print(f"PageLamp listening on http://{host}:{port}  (GET /read?url=...)")
    web.run_app(build_app(settings, allowed), host=host, port=port, print=None)
