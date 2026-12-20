from aiohttp.test_utils import TestClient, TestServer

from pagelamp.core import Settings
from pagelamp.http_server import build_app


async def _client():
    client = TestClient(TestServer(build_app(Settings(allow_private_hosts=True, per_host_delay=0))))
    await client.start_server()
    return client


async def test_health_and_validation():
    c = await _client()
    try:
        assert (await (await c.get("/health")).json())["ok"]
        assert (await c.get("/read")).status == 400
        assert (await c.get("/read", params={"url": "x", "mode": "stealth"})).status == 400
        assert (await c.get("/read", params={"url": "x", "max_chars": "lots"})).status == 400
    finally:
        await c.close()


async def test_read_json_and_markdown(site):
    c = await _client()
    try:
        r = await c.get("/read", params={"url": f"{site}/article"})
        body = await r.json()
        assert r.status == 200 and body["ok"] and body["mode"] == "http"
        r = await c.post("/read", json={"url": f"{site}/article", "format": "md"})
        assert r.status == 200 and "Why visual timers work" in await r.text()
        r = await c.get("/read", params={"url": f"{site}/private/page"})
        assert r.status == 403  # refused by robots.txt
    finally:
        await c.close()


async def test_bad_input_is_400_not_500():
    c = await _client()
    try:
        for body in ({"url": "https://example.com", "max_chars": []},
                     {"url": "https://example.com", "timeout": {}},
                     {"url": "https://example.com", "timeout": True},
                     {"url": "https://example.com", "max_chars": -5},
                     {"url": "https://example.com", "timeout": 999999},
                     {"url": "https://example.com", "format": "xml"},
                     [["url", "https://example.com"]], 123):
            r = await c.post("/read", json=body)
            assert r.status == 400, (body, r.status)
        r = await c.get("/read", params={"url": "https://example.com", "timeout": "0"})
        assert r.status == 400
    finally:
        await c.close()


async def test_foreign_host_header_is_refused():
    c = await _client()
    try:
        r = await c.get("/health", headers={"Host": "attacker.example"})
        assert r.status == 403
        r = await c.get("/health", headers={"Host": "localhost:8787"})
        assert r.status == 200
    finally:
        await c.close()


async def test_private_addresses_refused_by_default():
    client = TestClient(TestServer(build_app(Settings(per_host_delay=0, respect_robots=False))))
    await client.start_server()
    try:
        r = await client.get("/read", params={"url": "http://127.0.0.1:9/x"})
        assert r.status == 403 and (await r.json())["mode"] == "blocked"
    finally:
        await client.close()


async def test_unicode_digits_and_site_inputs(site):
    c = await _client()
    try:
        for name in ("max_chars", "timeout", "start"):
            r = await c.get("/read", params={"url": f"{site}/article", name: "\u00b2"})
            assert r.status == 400
        assert (await c.get("/site", params={"url": "file:///etc/passwd"})).status == 400
        assert (await c.get("/site", params={"url": f"{site}/docs/", "file": "bogus"})).status == 400
        assert (await c.get("/site", params={"url": f"{site}/docs/", "max_pages": "500"})).status == 400
        r = await c.get("/site", params={"url": f"{site}/docs/a", "max_pages": "3"})
        assert r.status == 200 and "# " in await r.text()
    finally:
        await c.close()
