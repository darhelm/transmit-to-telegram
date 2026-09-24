import json

import pytest

from ttt_search.results import Result, btih, merge, parse_line

HASH = "c9e15763f722f23e98a29decdfae341b98d53056"


def line(**over):
    base = {"link": f"magnet:?xt=urn:btih:{HASH}&dn=x", "name": "Show S01", "size": 1024,
            "seeds": 5, "leech": 1, "engine_url": "https://nyaa.si",
            "desc_link": "https://nyaa.si/view/1", "pub_date": 1700000000}
    base.update(over)
    return json.dumps(base)


def test_valid_line():
    r = parse_line(line(), "nyaasi")
    assert r == Result("Show S01", 1024, 5, 1, f"magnet:?xt=urn:btih:{HASH}&dn=x",
                       "https://nyaa.si/view/1", 1700000000, "https://nyaa.si", "nyaasi", HASH)


@pytest.mark.parametrize("raw", [
    "not json", "", "[]", "null", json.dumps({"name": "x"}),
    line(link="javascript:alert(1)"), line(link="file:///etc/passwd"), line(link=""),
    line(name=""), line(name=None), line(link="magnet:?" + "a" * 5000),
])
def test_invalid_lines_are_dropped(raw):
    assert parse_line(raw, "p") is None


def test_fields_are_cleaned():
    r = parse_line(line(name="a\x00b\nc" + "x" * 500, seeds=-1, leech="7", size="1.5 GB",
                        desc_link="javascript:x", pub_date="soon"), "p")
    assert r.name.startswith("abc") and len(r.name) == 300
    assert (r.seeds, r.leech, r.size) == (0, 7, int(1.5 * 2**30))
    assert (r.desc_link, r.pub_date) == ("", -1)


def test_http_torrent_links_have_no_hash():
    r = parse_line(line(link="https://site.example/get/1.torrent"), "p")
    assert r.info_hash is None


def test_btih_base32():
    import base64
    b32 = base64.b32encode(bytes.fromhex(HASH)).decode()
    assert btih(f"magnet:?xt=urn:btih:{b32}") == HASH
    assert btih("https://x") is None


def test_merge_dedupes_sorts_and_caps():
    a = parse_line(line(seeds=5), "a")
    b = parse_line(line(seeds=50), "b")  # same hash, more seeds: wins
    c = parse_line(line(link="https://x.example/1.torrent", name="Other", seeds=9), "c")
    # same name (ignoring case) and size as c: a duplicate
    d = parse_line(line(link="https://y.example/2.torrent", name="other", seeds=3), "d")
    merged = merge([[a, c], [b, d]], limit=10)
    assert [(r.plugin, r.seeds) for r in merged] == [("b", 50), ("c", 9)]
    assert merge([[a, c], [b, d]], limit=1) == [merged[0]]


@pytest.mark.parametrize("raw", [
    '{"link": "magnet:?x", "name": "a", "seeds": Infinity}',
    '{"link": "magnet:?x", "name": "a", "size": NaN}',
    '{"link": "magnet:?x", "name": "a", "size": "' + "9" * 400 + ' GB"}',
    '{"link": "magnet:?x", "name": "a", "pub_date": 1e30}',
    '{"link": "magnet:?x", "name": "a", "leech": -Infinity}',
])
def test_non_finite_and_huge_numbers_never_crash(raw):
    r = parse_line(raw, "p")
    assert r is not None
    assert 0 <= r.seeds <= 10_000_000 and r.leech >= 0
    assert r.size == -1 or 0 <= r.size <= 2 ** 50
    assert r.pub_date == -1 or 0 < r.pub_date < 2 ** 32
