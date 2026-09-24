import time

import pytest

from ttt.db import Database
from ttt.history import (
    CANCELLED,
    FAILED,
    SENT,
    TOO_LARGE,
    History,
    outcome_for,
    source_of,
)
from ttt.torrent.validate import InvalidTorrent, parse_magnet, parse_torrent_bytes

HASH = "c9e15763f722f23e98a29decdfae341b98d53056"


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "db.sqlite3")
    await database.open()
    yield database
    await database.close()


@pytest.mark.parametrize("state,key,expected", [
    ("done", "", SENT),
    ("cancelled", "cancelled", CANCELLED),
    ("cancelled", "confirm_expired", CANCELLED),
    ("failed", "err_too_large", TOO_LARGE),
    ("failed", "err_too_large_now", TOO_LARGE),
    ("failed", "download_failed", FAILED),
    ("failed", "err_internal", FAILED),
])
def test_outcome_for(state, key, expected):
    assert outcome_for(state, key) == expected


async def test_record_magnet_and_rebuild(db):
    history = History(db, keep=50, days=30)
    source = parse_magnet(f"magnet:?xt=urn:btih:{HASH}&dn=x")
    entry_id = await history.record(7, 1, source)
    await history.describe(entry_id, "X", 10)
    await history.finish(entry_id, SENT)
    entry = await db.get_download(7, entry_id)
    assert (entry.name, entry.outcome) == ("X", SENT)
    assert source_of(entry, 5_000_000) == source


async def test_record_torrent_file_and_rebuild(db, make_torrent):
    data, _ = make_torrent()
    source = parse_torrent_bytes(data, 5_000_000)
    history = History(db, keep=50, days=30)
    entry_id = await history.record(7, 1, source)
    rebuilt = source_of(await db.get_download(7, entry_id), 5_000_000)
    assert rebuilt.info_hash == source.info_hash and rebuilt.data == data


async def test_corrupt_stored_torrent_is_rejected(db):
    await db.add_download(7, 1, "ab" * 20, "torrent", None, b"not a torrent", 50)
    (entry,) = await db.list_downloads(7, 0, 1)
    with pytest.raises(InvalidTorrent):
        source_of(await db.get_download(7, entry.id), 5_000_000)


async def test_none_entry_ids_are_ignored(db):
    history = History(db, keep=50, days=30)
    await history.describe(None, "x", 1)
    await history.finish(None, SENT)  # no error


async def test_purge_uses_days(db):
    history = History(db, keep=50, days=30)
    entry_id = await history.record(7, 1, parse_magnet(f"magnet:?xt=urn:btih:{HASH}"))
    assert await history.purge(now=time.time()) == 0
    assert await history.purge(now=time.time() + 31 * 86400) == 1
    assert await db.get_download(7, entry_id) is None
