import time

from ttt.cleanup import Cleaner
from ttt.db import AUTHORIZED, BANNED, Database


class FakeClient:
    def __init__(self):
        self.deleted = []

    async def delete_messages(self, chat_id, ids):
        self.deleted.append((chat_id, sorted(ids)))


async def test_group_lifecycle(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    await db.open()
    root = tmp_path / "downloads"
    (root / "7").mkdir(parents=True)
    client = FakeClient()
    cleaner = Cleaner(db, client, root)
    done = []

    async def on_done(grp):
        done.append(grp)

    cleaner.on_group_done(on_done)

    await cleaner.track("job:7", 100, [1, 2])  # not scheduled yet
    await cleaner.track_path("job:7", root / "7")
    await cleaner.tick()
    assert client.deleted == [] and (root / "7").exists()

    await cleaner.schedule("job:7", -1)  # due now
    await cleaner.tick()
    assert client.deleted == [(100, [1, 2])]
    assert not (root / "7").exists()
    assert done == ["job:7"]
    await db.close()


async def test_forget_and_reschedule(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    await db.open()
    client = FakeClient()
    cleaner = Cleaner(db, client, tmp_path)
    await cleaner.track("g", 1, [10, 11], delay=-1)
    await cleaner.forget(1, 11)
    await cleaner.schedule("g", 3600)  # restarted timer: not due any more
    await cleaner.tick()
    assert client.deleted == []
    await db.schedule_group("g", time.time() - 1)
    await cleaner.tick()
    assert client.deleted == [(1, [10])]
    await db.close()


async def test_users_and_jobs(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    await db.open()
    await db.set_status(5, AUTHORIZED, "alice", "Alice")
    await db.set_status(5, BANNED)  # keeps the names
    user = await db.get_user(5)
    assert (user.status, user.username) == (BANNED, "alice")
    assert await db.count_users() == 1

    job = await db.create_job(5, 5, "ab" * 20, "downloading")
    await db.update_job(job, down_bps=100.0)
    assert await db.fail_unfinished_jobs() == [(job, 5, 5)]
    assert await db.fail_unfinished_jobs() == []
    await db.close()
