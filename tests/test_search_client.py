import json

import httpx
import pytest

from ttt.search.client import (
    QueryError,
    SearchClient,
    SearchUnavailable,
    clean_query,
)

HIT = {"name": "Frieren 01", "size": 1024, "seeds": 5, "leech": 1,
       "link": "magnet:?xt=urn:btih:" + "a" * 40, "desc_link": "https://nyaa.si/view/1",
       "pub_date": 1700000000, "engine_url": "https://nyaa.si", "plugin": "nyaasi",
       "info_hash": "a" * 40}


def client(handler):
    return SearchClient("http://search:8080", transport=httpx.MockTransport(handler))


async def test_search_posts_json_and_parses_hits():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"results": [HIT], "searched": 3, "failed": 1})

    hits, searched, failed = await client(handler).search("anime", "frieren", {"x"}, True)
    assert seen["body"] == {"category": "anime", "query": "frieren", "disabled": ["x"],
                            "adult": True}
    assert (hits[0].name, hits[0].plugin, searched, failed) == ("Frieren 01", "nyaasi", 3, 1)


@pytest.mark.parametrize("bad", [
    {**HIT, "link": "javascript:alert(1)"}, {**HIT, "name": ""}, {**HIT, "name": None},
    {**HIT, "seeds": "many"}, "not a dict",
])
async def test_bad_hits_are_dropped(bad):
    def handler(request):
        return httpx.Response(200, json={"results": [bad, HIT], "searched": 1, "failed": 0})

    hits, _, _ = await client(handler).search("all", "x", set(), False)
    assert [h.name for h in hits] == ["Frieren 01"]


async def test_unsafe_desc_link_is_blanked():
    def handler(request):
        return httpx.Response(200, json={"results": [{**HIT, "desc_link": "javascript:x"}],
                                         "searched": 1, "failed": 0})

    (hit,), _, _ = await client(handler).search("all", "x", set(), False)
    assert hit.desc_link == ""


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(500, json={"error": "boom"}),
    lambda r: httpx.Response(200, content=b"not json"),
    lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r)),
])
async def test_service_problems_raise_unavailable(handler):
    with pytest.raises(SearchUnavailable):
        await client(handler).search("all", "x", set(), False)


async def test_plugins_and_resolve():
    def handler(request):
        if request.url.path == "/plugins":
            return httpx.Response(200, json={"plugins": [{
                "id": "nyaasi", "name": "Nyaa", "site": "https://nyaa.si", "categories": ["all"],
                "adult": False, "status": "healthy", "checked_at": 1.0, "error": "",
                "update_available": False}]})
        body = json.loads(request.content)
        if body["plugin"] == "nope":
            return httpx.Response(404, json={"error": "unknown"})
        return httpx.Response(200, json={"magnet": "magnet:?xt=urn:btih:" + "b" * 40})

    c = client(handler)
    (info,) = await c.plugins()
    assert (info.id, info.status, info.categories) == ("nyaasi", "healthy", ("all",))
    assert (await c.resolve("nyaasi", "https://nyaa.si/1"))["magnet"].startswith("magnet:")
    with pytest.raises(LookupError):
        await c.resolve("nope", "https://x/1")


@pytest.mark.parametrize("raw,expected", [
    ("  frieren  ", "frieren"), ("a\x00b\nc", "a b c"), ("x" * 500, "x" * 200),
    ("'); DROP TABLE users; --", "'); DROP TABLE users; --"),
])
def test_clean_query(raw, expected):
    assert clean_query(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "\x00\n"])
def test_empty_query_rejected(raw):
    with pytest.raises(QueryError):
        clean_query(raw)


async def test_malformed_counts_are_unavailable():
    def handler(request):
        return httpx.Response(200, json={"results": [HIT], "searched": "lots", "failed": None})

    with pytest.raises(SearchUnavailable):
        await client(handler).search("all", "x", set(), False)
