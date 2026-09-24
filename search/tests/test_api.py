import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ttt_search.api import make_app
from ttt_search.manifest import Plugin
from ttt_search.sandbox import RunResult
from ttt_search.service import SearchService

P = Plugin("nyaa", "nyaa.py", "Nyaa", "https://nyaa.si", "https://raw/nyaa", "0" * 64,
           ("all", "anime"), False, True, "2024")


async def runner(plugin_file, support_dir, args, timeout, max_output=1 << 20, max_lines=None,
                 grace=None):
    if args[0] == "resolve":
        return RunResult([json.dumps({"magnet": "magnet:?xt=urn:btih:" + "a" * 40})], "", 0,
                         False, False)
    line = json.dumps({"link": "magnet:?xt=urn:btih:" + "b" * 40, "name": "hit", "size": 1,
                       "seeds": 1, "leech": 0, "engine_url": "https://nyaa.si"})
    return RunResult([line], "", 0, False, False)


@pytest.fixture
async def client():
    service = SearchService([P], "/plugins", runner=runner)
    async with TestClient(TestServer(make_app(service))) as c:
        yield c


async def test_health_and_plugins(client):
    assert (await (await client.get("/health")).json()) == {"ok": True, "plugins": 1}
    body = await (await client.get("/plugins")).json()
    assert body["plugins"][0]["id"] == "nyaa"


async def test_search(client):
    resp = await client.post("/search", json={"category": "anime", "query": "frieren",
                                              "disabled": [], "adult": True})
    assert resp.status == 200
    body = await resp.json()
    assert body["results"][0]["name"] == "hit" and body["searched"] == 1


@pytest.mark.parametrize("payload", [
    {}, {"category": "anime"}, {"category": "nope", "query": "x", "disabled": [], "adult": True},
    {"category": "anime", "query": 5, "disabled": [], "adult": True},
    {"category": "anime", "query": "   ", "disabled": [], "adult": True},
    {"category": "anime", "query": "x", "disabled": "nyaa", "adult": True},
    {"category": "anime", "query": "x", "disabled": [], "adult": "yes"},
    [1, 2], "string",
])
async def test_bad_search_requests_are_400(client, payload):
    resp = await client.post("/search", json=payload)
    assert resp.status == 400 and "error" in await resp.json()


async def test_non_json_and_oversized_bodies(client):
    assert (await client.post("/search", data=b"{nope")).status == 400
    assert (await client.post("/search", data=b"x" * 70_000)).status == 413


async def test_resolve(client):
    ok = await client.post("/resolve", json={"plugin": "nyaa", "link": "https://nyaa.si/1"})
    assert (await ok.json())["magnet"].startswith("magnet:?")
    missing = await client.post("/resolve", json={"plugin": "zzz", "link": "https://x/1"})
    assert missing.status == 404
    bad = await client.post("/resolve", json={"plugin": "nyaa", "link": "file:///etc/passwd"})
    assert bad.status == 400


async def test_healthcheck_starts_in_background(client):
    resp = await client.post("/healthcheck")
    assert resp.status == 202
