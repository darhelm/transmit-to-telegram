import json

import pytest

from ttt_search.manifest import Plugin
from ttt_search.results import Result
from ttt_search.sandbox import RunResult
from ttt_search.service import QueryError, SearchService, clean_query


def plugin(pid, categories=("all",), adult=False, download_torrent=False):
    return Plugin(pid, f"{pid}.py", pid, f"https://{pid}.example", "https://raw/" + pid,
                  "0" * 64, tuple(categories), adult, download_torrent, "2024")


def row(name, seeds=1, link=None):
    return json.dumps({"link": link or "magnet:?xt=urn:btih:" + f"{abs(hash(name)):040x}"[:40],
                       "name": name, "size": 1, "seeds": seeds, "leech": 0,
                       "engine_url": "https://x.example"})


class FakeRunner:
    def __init__(self, outputs=None, fail=(), timeout=()):
        self.outputs = outputs or {}
        self.fail, self.timeout = set(fail), set(timeout)
        self.calls = []

    async def __call__(self, plugin_file, support_dir, args, timeout,
                       max_output=1 << 20, max_lines=None, grace=None):
        self.calls.append(args)
        pid = args[1]
        if pid in self.timeout:
            return RunResult([], "", None, True, False)
        if pid in self.fail:
            return RunResult([], "Traceback: boom", 1, False, False)
        return RunResult(self.outputs.get(pid, [row(pid)]), "", 0, False, False)


PLUGINS = [plugin("nyaa", ("all", "anime")), plugin("tpb", ("all", "movies", "tv")),
           plugin("xxx", ("all",), adult=True), plugin("dl", ("all",), download_torrent=True)]


def service(runner, **kw):
    return SearchService(PLUGINS, "/plugins", runner=runner, **kw)


def ids(plugins):
    return [p.id for p in plugins]


def test_select_rules():
    s = service(FakeRunner())
    assert ids(s.select("anime", set(), adult=True)) == ["nyaa"]
    assert ids(s.select("adult", set(), adult=True)) == ["xxx"]
    assert ids(s.select("adult", set(), adult=False)) == []
    assert ids(s.select("all", set(), adult=True)) == ["nyaa", "tpb", "xxx", "dl"]
    assert ids(s.select("all", set(), adult=False)) == ["nyaa", "tpb", "dl"]
    assert ids(s.select("all", {"tpb"}, adult=False)) == ["nyaa", "dl"]


@pytest.mark.parametrize("raw,expected", [
    ("  frieren  ", "frieren"),
    ("a\x00b\nc\td", "a b c d"),
    ("فریرن", "فریرن"),
    ("x" * 10_000, "x" * 200),
])
def test_clean_query(raw, expected):
    assert clean_query(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "\x00\n\t"])
def test_empty_queries_are_rejected(raw):
    with pytest.raises(QueryError):
        clean_query(raw)


async def test_search_quotes_query_and_merges():
    runner = FakeRunner({"nyaa": [row("A", 5)], "tpb": [row("B", 9), "junk"]})
    result = await service(runner).search("all", "a b&c;", set(), adult=False)
    assert [r["name"] for r in result["results"]] == ["B", "A", "dl"]
    assert result == {**result, "searched": 3, "failed": 0}
    assert {tuple(c[2:]) for c in runner.calls} == {("all", "a%20b%26c%3B")}


async def test_failures_and_timeouts_are_counted_not_raised():
    runner = FakeRunner(fail={"nyaa"}, timeout={"tpb"})
    result = await service(runner).search("all", "x", set(), adult=False)
    assert (result["searched"], result["failed"]) == (3, 2)
    assert [r["plugin"] for r in result["results"]] == ["dl"]


async def test_no_matching_plugins_is_empty_not_error():
    result = await service(FakeRunner()).search("books", "x", set(), adult=True)
    assert result == {"results": [], "searched": 0, "failed": 0}


async def test_unhealthy_plugins_are_skipped_until_they_recover():
    runner = FakeRunner(fail={"nyaa"})
    s = service(runner)
    await s.healthcheck()
    assert {p["id"]: p["status"] for p in s.status()}["nyaa"] == "failing"
    assert "nyaa" not in ids(s.select("all", set(), adult=False))
    runner.fail.clear()
    await s.healthcheck()
    assert "nyaa" in ids(s.select("all", set(), adult=False))


async def test_healthcheck_with_zero_results_is_failing():
    s = service(FakeRunner({"tpb": []}))
    await s.healthcheck()
    status = {p["id"]: p for p in s.status()}
    assert status["tpb"]["status"] == "failing" and status["nyaa"]["status"] == "healthy"


async def test_deadline_skips_plugins_not_finished_in_time():
    import asyncio

    class Slow(FakeRunner):
        async def __call__(self, *a, **kw):
            await asyncio.sleep(0.5)
            return await super().__call__(*a, **kw)

    result = await service(Slow(), deadline=0.2).search("all", "x", set(), adult=False)
    assert result["results"] == [] and result["failed"] == result["searched"] == 3


async def test_resolve_only_for_plugins_with_download_torrent():
    runner = FakeRunner({"dl": [json.dumps({"magnet": "magnet:?xt=urn:btih:" + "e" * 40})]})
    s = service(runner)
    assert await s.resolve("dl", "https://dl.example/1") == {
        "magnet": "magnet:?xt=urn:btih:" + "e" * 40}
    with pytest.raises(KeyError):
        await s.resolve("nyaa", "https://x/1")
    with pytest.raises(KeyError):
        await s.resolve("nope", "https://x/1")


async def test_update_check_flags_changed_sources():
    async def fetch(url):
        return b"changed" if url.endswith("nyaa") else None

    s = service(FakeRunner(), fetch=fetch)
    await s.check_updates()
    flags = {p["id"]: p["update_available"] for p in s.status()}
    assert flags == {"nyaa": True, "tpb": False, "xxx": False, "dl": False}


def test_result_dicts_are_json_serializable():
    r = Result("n", 1, 1, 0, "magnet:?x", "", -1, "", "p", None)
    json.dumps(r.to_dict())


async def test_timed_out_plugin_with_results_counts_as_working():
    class Partial(FakeRunner):
        async def __call__(self, plugin_file, support_dir, args, timeout,
                           max_output=1 << 20, max_lines=None, grace=None):
            self.calls.append(args)
            return RunResult([row(args[1] + "-partial")], "", None, True, False)

    s = service(Partial())
    result = await s.search("all", "x", set(), adult=False)
    assert result["failed"] == 0 and len(result["results"]) == 3
    await s.healthcheck()
    assert {p["status"] for p in s.status()} == {"healthy"}


async def test_health_checks_never_delay_user_searches():
    import asyncio

    release = asyncio.Event()

    class HealthBlocks(FakeRunner):
        async def __call__(self, plugin_file, support_dir, args, timeout,
                           max_output=1 << 20, max_lines=None, grace=None):
            if args[0] == "search" and args[3] == "2024":  # the health-check query
                await release.wait()
            return await super().__call__(plugin_file, support_dir, args, timeout, max_output)

    s = service(HealthBlocks(), concurrency=1)
    check = asyncio.create_task(s.healthcheck())
    await asyncio.sleep(0.05)  # health checks now hold their own slots
    result = await asyncio.wait_for(s.search("anime", "x", set(), adult=False), 2)
    assert result["searched"] == 1 and result["failed"] == 0
    release.set()
    await check


async def test_service_caps_results_per_plugin():
    seen = {}

    class Capture(FakeRunner):
        async def __call__(self, plugin_file, support_dir, args, timeout, max_output=1 << 20,
                           max_lines=None, grace=None):
            seen[args[1]] = max_lines
            return await super().__call__(plugin_file, support_dir, args, timeout, max_output)

    await service(Capture(), max_results=100).search("anime", "x", set(), adult=False)
    assert seen == {"nyaa": 100}


async def test_service_passes_the_result_grace_period():
    seen = {}

    class Capture(FakeRunner):
        async def __call__(self, plugin_file, support_dir, args, timeout, max_output=1 << 20,
                           max_lines=None, grace=None):
            seen[args[1]] = grace
            return await super().__call__(plugin_file, support_dir, args, timeout, max_output)

    await service(Capture(), grace=5.0).search("anime", "x", set(), adult=False)
    assert seen == {"nyaa": 5.0}


def test_clean_query_drops_unencodable_characters():
    assert clean_query("a\ud800b") == "ab"


async def test_resolve_gets_room_for_a_5_mb_torrent():
    seen = {}

    class Capture(FakeRunner):
        async def __call__(self, plugin_file, support_dir, args, timeout,
                           max_output=1 << 20, max_lines=None, grace=None):
            seen["max_output"] = max_output
            return RunResult([json.dumps({"magnet": "magnet:?xt=urn:btih:" + "e" * 40})], "", 0,
                             False, False)

    await service(Capture()).resolve("dl", "https://dl.example/1")
    assert seen["max_output"] >= 5 * 1024 * 1024 * 4 // 3


async def test_failed_plugins_are_logged(caplog):
    import logging
    caplog.set_level(logging.INFO, logger="ttt_search.service")
    await service(FakeRunner(fail={"nyaa"}, timeout={"tpb"})).search("all", "x", set(), False)
    text = caplog.text
    assert "nyaa" in text and "tpb" in text


async def test_healthcheck_is_not_started_twice():
    import asyncio
    gate = asyncio.Event()

    class Slow(FakeRunner):
        async def __call__(self, *a, **kw):
            await gate.wait()
            return await super().__call__(*a[:4])

    s = service(Slow())
    assert s.start_healthcheck() is True
    await asyncio.sleep(0)
    assert s.start_healthcheck() is False
    gate.set()
    await asyncio.sleep(0.05)
    assert s.start_healthcheck() is True
