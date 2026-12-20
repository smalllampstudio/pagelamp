"""A small local HTTP API: GET /read?url=... returns JSON (or Markdown with format=md)."""
from __future__ import annotations

import json

from aiohttp import web

from .core import MODES, Reader, Settings


def build_app(settings: Settings | None = None) -> web.Application:
    reader = Reader(settings)

    async def read(request: web.Request) -> web.StreamResponse:
        params = dict(request.query)
        if request.method == "POST":
            try:
                params.update(await request.json())
            except Exception:
                return web.json_response({"error": "body must be JSON"}, status=400)
        url = str(params.get("url") or "").strip()
        if not url:
            return web.json_response({"error": "url is required"}, status=400)
        mode = params.get("mode", "auto")
        if mode not in MODES:
            return web.json_response({"error": f"mode must be one of {', '.join(MODES)}"}, status=400)
        raw = str(params.get("full_page", "")).lower() in ("1", "true", "yes")
        try:
            max_chars = int(params.get("max_chars") or 0) or None
            timeout = int(params.get("timeout") or 30)
        except ValueError:
            return web.json_response({"error": "max_chars and timeout must be numbers"}, status=400)
        page = await reader.read(url, mode=mode, raw=raw, max_chars=max_chars, timeout=timeout)
        status = 200 if page.ok else 502
        if str(params.get("format", "")).lower() in ("md", "markdown"):
            return web.Response(text=page.markdown or (page.error or ""), status=status,
                                content_type="text/markdown")
        return web.json_response(page.to_dict(), status=status,
                                 dumps=lambda o: json.dumps(o, ensure_ascii=False))

    async def health(_request):
        return web.json_response({"ok": True, "browser_open": reader.browser_open})

    async def cleanup(_app):
        await reader.close()

    app = web.Application()
    app.router.add_route("GET", "/read", read)
    app.router.add_route("POST", "/read", read)
    app.router.add_get("/health", health)
    app.on_cleanup.append(cleanup)
    return app


def serve(host: str = "127.0.0.1", port: int = 8787, settings: Settings | None = None) -> None:
    print(f"PageLamp listening on http://{host}:{port}  (GET /read?url=...)")
    web.run_app(build_app(settings), host=host, port=port, print=None)
