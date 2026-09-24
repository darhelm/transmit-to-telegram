import time

import pytest

from ttt.db import AUTHORIZED, Database


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "db.sqlite3")
    await database.open()
    yield database
    await database.close()


async def test_add_list_get_scoped(db):
    a = await db.add_search(7, "anime", "frieren", 20)
    await db.add_search(8, "all", "ubuntu", 20)
    (entry,) = await db.list_searches(7, 0, 10)
    assert (entry.id, entry.category, entry.query) == (a, "anime", "frieren")
    assert await db.get_search(8, a) is None and await db.count_searches(7) == 1


async def test_keep_newest_n(db):
    ids = [await db.add_search(7, "all", f"q{i}", 3) for i in range(5)]
    assert [e.id for e in await db.list_searches(7, 0, 10)] == list(reversed(ids[-3:]))


async def test_clear_purge_and_user_removal_include_searches(db):
    old = await db.add_search(7, "all", "old", 20)
    await db.add_search(7, "all", "new", 20)
    await db.conn.execute("UPDATE history_searches SET created_at = 0 WHERE id = ?", (old,))
    await db.conn.commit()
    assert await db.purge_history(int(time.time()) - 60) == 1
    await db.clear_history(7)
    assert await db.count_searches(7) == 0
    await db.add_search(8, "all", "x", 20)
    await db.set_status(8, AUTHORIZED)
    await db.delete_user(8)
    assert await db.count_searches(8) == 0
