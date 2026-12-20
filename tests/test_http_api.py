from aiohttp.test_utils import TestClient, TestServer

from pagelamp.core import Settings
from pagelamp.http_server import build_app


async def _client():
    client = TestClient(TestServer(build_app(Settings(per_host_delay=0))))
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
        assert r.status == 502
    finally:
        await c.close()
