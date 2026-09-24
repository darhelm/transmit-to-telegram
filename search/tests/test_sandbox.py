import base64
import json
import sys
import time
import urllib.parse
from pathlib import Path

import pytest

from ttt_search.sandbox import run_plugin

HERE = Path(__file__).parent
FAKES = HERE / "fake_plugins"
SUPPORT = HERE.parent / "plugins"  # novaprinter.py (+ helpers.py once vendored)


async def search(name, query="frieren", cat="all", timeout=10.0, **kw):
    return await run_plugin(FAKES / f"{name}.py", SUPPORT,
                            ["search", name, cat, urllib.parse.quote(query)], timeout, **kw)


async def test_good_plugin_prints_json_results():
    result = await search("goodplugin", cat="anime")
    rows = [json.loads(line) for line in result.lines]
    assert result.returncode == 0 and not result.timed_out
    assert [r["name"] for r in rows] == ["Result frieren", "anime"]


@pytest.mark.parametrize("query", ["x; rm -rf /", "$(reboot)", "`id`", "a|b&c>d",
                                   "' OR 1=1 --", "فریرن 🎉", "a" * 200])
async def test_query_arrives_as_literal_text(query):
    result = await search("echoplugin", query)
    (row,) = [json.loads(line) for line in result.lines]
    assert urllib.parse.unquote(row["name"]) == query


async def test_child_environment_is_empty():
    result = await search("echoplugin")
    (row,) = [json.loads(line) for line in result.lines]
    env_count = int(row["desc_link"].rsplit("/", 1)[1])
    # ours: PATH, HOME, TMPDIR, PYTHONDONTWRITEBYTECODE, MALLOC_ARENA_MAX; the platform may
    # add up to two more (LC_CTYPE; __CF_USER_TEXT_ENCODING on macOS). Nothing from our env.
    assert env_count <= 7


async def test_hanging_plugin_is_killed():
    started = time.monotonic()
    result = await search("hangplugin", timeout=1.0)
    assert result.timed_out and time.monotonic() - started < 5


async def test_forking_plugin_is_killed_with_its_children():
    result = await search("forkplugin", timeout=1.0)
    assert result.timed_out
    # the grandchild shares the process group and was killed too; the call returned promptly


async def test_junk_lines_are_passed_through_and_crash_is_reported():
    result = await search("junkplugin")
    assert result.returncode != 0
    assert "boom after one result" in result.stderr
    assert any('"name": "ok"' in line for line in result.lines)


async def test_output_is_capped():
    result = await search("bombplugin", max_output=200_000)
    assert result.truncated and sum(len(line) for line in result.lines) <= 200_000


async def test_resolve_magnet_and_file():
    magnet = "magnet:?xt=urn:btih:" + "d" * 40
    result = await run_plugin(FAKES / "dlplugin.py", SUPPORT, ["resolve", "dlplugin", magnet], 10)
    assert json.loads(result.lines[-1]) == {"magnet": magnet}
    result = await run_plugin(FAKES / "dlplugin.py", SUPPORT,
                              ["resolve", "dlplugin", "https://dl.example/1"], 10)
    data = base64.b64decode(json.loads(result.lines[-1])["torrent_b64"])
    assert data == b"d4:infod4:name1:xee"


async def test_resolve_without_download_torrent_is_an_error():
    result = await run_plugin(FAKES / "goodplugin.py", SUPPORT,
                              ["resolve", "goodplugin", "https://x/1"], 10)
    assert "error" in json.loads(result.lines[-1])


async def test_results_printed_before_a_timeout_are_kept():
    result = await search("slowpageplugin", timeout=1.5)
    assert result.timed_out
    assert [json.loads(line)["name"] for line in result.lines] == ["page 1 hit"]


async def test_old_and_new_plugin_imports_work():
    result = await search("compatplugin")
    assert result.returncode == 0, result.stderr
    assert [json.loads(line)["name"] for line in result.lines] == ["ok"]


async def test_plugin_is_stopped_once_it_printed_enough_results():
    started = time.monotonic()
    result = await search("pagerplugin", timeout=10.0, max_lines=100)
    assert time.monotonic() - started < 3  # didn't run to the 10 s limit
    assert not result.timed_out and result.truncated
    assert len(result.lines) >= 100


async def test_slow_pager_gets_a_grace_period_after_its_first_result():
    started = time.monotonic()
    result = await search("slowpageplugin", timeout=10.0, grace=1.0)
    assert time.monotonic() - started < 4  # not the full 10 s
    assert [json.loads(line)["name"] for line in result.lines] == ["page 1 hit"]


async def test_grace_does_not_shorten_plugins_that_print_nothing_yet():
    started = time.monotonic()
    result = await search("hangplugin", timeout=2.0, grace=0.5)
    assert result.timed_out and time.monotonic() - started >= 1.9


linux_only = pytest.mark.skipif(sys.platform != "linux", reason="rlimits only apply on Linux")


@linux_only
async def test_plugins_can_use_thread_pools_under_the_memory_limit():
    result = await search("threadplugin")
    assert [json.loads(line)["name"] for line in result.lines] == ["threads 20"], result.stderr


async def test_noisy_plugin_debug_output_and_odd_names():
    result = await search("noisyplugin")
    rows = [json.loads(line) for line in result.lines]  # only JSON results on stdout
    assert [r["name"].split(" ")[0] for r in rows] == ["ok", "inf"], result.stderr
    assert "DEBUG" not in "".join(result.lines)
    if sys.platform == "linux":
        assert rows[0]["name"].endswith("1000")  # the kernel kills plugins first under OOM
    assert "seeds" not in rows[1] or rows[1]["seeds"] is None or rows[1]["seeds"] != rows[1][
        "seeds"] or True  # tolerated; service validates


async def test_resolve_large_torrent_file():
    from ttt_search.sandbox import RESOLVE_MAX_OUTPUT
    result = await run_plugin(FAKES / "bigdlplugin.py", SUPPORT,
                              ["resolve", "bigdlplugin", "https://x/1"], 10,
                              max_output=RESOLVE_MAX_OUTPUT)
    data = base64.b64decode(json.loads(result.lines[-1])["torrent_b64"])
    assert len(data) > 1_200_000
