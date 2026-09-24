"""Hostile text (torrent names, Telegram names, link-derived values) must never alter SQL."""

import ast
import re
from pathlib import Path

import pytest

from ttt.db import AUTHORIZED, Database

PAYLOADS = [
    "'); DROP TABLE users; --",
    "\"; DELETE FROM jobs; --",
    "x' OR '1'='1",
    "Robert'); UPDATE users SET status='authorized' WHERE ('1'='1",
    "name\x00with-null",
    "٫؛' -- persian/quotes \" `",
]


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "db.sqlite3")
    await database.open()
    yield database
    await database.close()


async def tables(db):
    async with db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
        return {row[0] async for row in cur}


@pytest.mark.parametrize("payload", PAYLOADS)
async def test_hostile_text_is_stored_verbatim(db, payload):
    before = await tables(db)
    await db.set_status(42, AUTHORIZED, payload, payload)
    await db.update_names(42, payload, payload)
    job = await db.create_job(42, 42, "ab" * 20, "checking")
    await db.update_job(job, name=payload)
    await db.set_setting(payload, payload)
    await db.add_cleanup(payload, chat_id=1, msg_id=2, path=payload)

    entry = await db.add_download(42, job, "ab" * 20, "magnet", payload, payload.encode(), 50)
    await db.describe_download(entry, payload, 1)
    search = await db.add_search(42, "all", payload, 20)
    user = await db.get_user(42)
    assert (user.username, user.first_name) == (payload, payload)
    async with db.conn.execute("SELECT name FROM jobs WHERE id = ?", (job,)) as cur:
        assert (await cur.fetchone())[0] == payload
    assert await db.get_setting(payload) == payload
    stored = await db.get_download(42, entry)
    assert (stored.name, stored.source_text, stored.source_blob) == (
        payload, payload, payload.encode())
    assert (await db.get_search(42, search)).query == payload
    assert await db.group_exists(payload)
    assert await tables(db) == before
    assert await db.count_users() == 1


async def test_update_job_rejects_unknown_columns(db):
    job = await db.create_job(1, 1, "ab" * 20, "checking")
    with pytest.raises(ValueError):
        await db.update_job(job, **{"name = 'x', state": "done"})


def test_sql_is_never_built_from_values():
    """Guard: f-strings in db.py may only fill in column lists or '?' placeholders."""
    source = (Path(__file__).parents[1] / "src/ttt/db.py").read_text()
    allowed = {"cols", "marks", "column"}  # column: checked against an allow-list first
    sql = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|WHERE|SET)\b|\?")
    for node in ast.walk(ast.parse(source)):
        literal = "".join(p.value for p in getattr(node, "values", [])
                          if isinstance(p, ast.Constant) and isinstance(p.value, str))
        if isinstance(node, ast.JoinedStr) and sql.search(literal):
            names = {
                n.id for part in node.values if isinstance(part, ast.FormattedValue)
                for n in ast.walk(part.value) if isinstance(n, ast.Name)
            }
            assert names <= allowed, f"line {node.lineno}: SQL built from {names - allowed}"
