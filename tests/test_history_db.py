import time

import pytest

from ttt.db import AUTHORIZED, Database


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "db.sqlite3")
    await database.open()
    yield database
    await database.close()


async def add(db, user_id, n=1, keep=50, blob=None):
    ids = []
    for i in range(n):
        ids.append(await db.add_download(user_id, 100 + i, f"{i:040x}", "magnet",
                                         f"magnet:?xt=urn:btih:{i:040x}", blob, keep))
    return ids


async def test_add_describe_outcome_and_get(db):
    (entry_id,) = await add(db, 7)
    await db.describe_download(entry_id, "Show S01", 1234)
    await db.set_download_outcome(entry_id, "sent")
    entry = await db.get_download(7, entry_id)
    assert (entry.name, entry.size, entry.outcome, entry.job_id) == ("Show S01", 1234, "sent", 100)
    assert entry.source_kind == "magnet" and entry.source_text.startswith("magnet:")


async def test_new_entries_start_running(db):
    (entry_id,) = await add(db, 7)
    assert (await db.get_download(7, entry_id)).outcome == "running"


async def test_entries_are_scoped_to_their_user(db):
    (mine,) = await add(db, 7)
    await add(db, 8)
    assert await db.get_download(8, mine) is None
    assert [e.id for e in await db.list_downloads(8, 0, 10)] != [mine]
    assert await db.count_downloads(7) == 1


async def test_list_is_newest_first_and_omits_blobs(db):
    ids = await add(db, 7, n=3, blob=b"d4:infoe")
    listed = await db.list_downloads(7, 0, 10)
    assert [e.id for e in listed] == list(reversed(ids))
    assert all(e.source_blob is None for e in listed)
    assert (await db.get_download(7, ids[0])).source_blob == b"d4:infoe"


async def test_keeps_only_newest_n_per_user(db):
    ids = await add(db, 7, n=5, keep=3)
    await add(db, 8, n=2, keep=3)
    assert [e.id for e in await db.list_downloads(7, 0, 10)] == list(reversed(ids[-3:]))
    assert await db.count_downloads(8) == 2


async def test_purge_by_age(db):
    old, new = await add(db, 7, n=2)
    await db.conn.execute("UPDATE history_downloads SET created_at = 0 WHERE id = ?", (old,))
    await db.conn.commit()
    assert await db.purge_history(int(time.time()) - 60) == 1
    assert [e.id for e in await db.list_downloads(7, 0, 10)] == [new]


async def test_clear_and_user_removal(db):
    await add(db, 7, n=2)
    await add(db, 8)
    await db.clear_history(7)
    assert await db.count_downloads(7) == 0 and await db.count_downloads(8) == 1
    await db.set_status(8, AUTHORIZED)
    await db.delete_user(8)
    assert await db.count_downloads(8) == 0
