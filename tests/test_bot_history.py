"""Bot wiring for 🕘 History: keyboard button, callback routing, ban clears history."""

import sys
import types

import pytest

try:
    import libtorrent  # noqa: F401
except ImportError:  # bot -> jobs -> engine imports libtorrent; not needed here
    sys.modules["libtorrent"] = types.ModuleType("libtorrent")

from ttt.bot import Bot, Target  # noqa: E402
from ttt.config import load_config  # noqa: E402
from ttt.db import AUTHORIZED, Database  # noqa: E402


class FakeMenu:
    def __init__(self):
        self.opened, self.callbacks = [], []

    async def open(self, chat_id, user):
        self.opened.append((chat_id, user.id))

    async def on_callback(self, event, user):
        self.callbacks.append((event.data, user.id))


class FakeJobs:
    def cancel_user(self, user_id):
        return False


class FakeClient:
    async def send_message(self, *args, **kwargs):
        return types.SimpleNamespace(id=1)

    async def edit_message(self, *args, **kwargs):
        pass


class FakeCallback:
    def __init__(self, data, sender_id):
        self.data = data.encode()
        self.sender_id = sender_id
        self.chat_id = sender_id

    async def answer(self, *args, **kwargs):
        pass


@pytest.fixture
async def bot(tmp_path):
    cfg = load_config({"BOT_TOKEN": "t", "ADMIN_ID": "1", "API_ID": "2", "API_HASH": "h",
                       "DATA_DIR": str(tmp_path)})
    db = Database(cfg.db_path)
    await db.open()
    await db.set_status(7, AUTHORIZED)
    menu = FakeMenu()
    b = Bot(cfg, db, FakeClient(), FakeJobs(), storage=None, history_menu=menu)
    yield types.SimpleNamespace(bot=b, db=db, menu=menu)
    await db.close()


def texts(rows):
    return [button.button.text if hasattr(button, "button") else button.text
            for row in rows for button in row]


def test_main_keyboard_has_history_for_everyone(bot):
    assert "🕘 History" in texts(bot.bot._main_keyboard("en", admin=False))
    assert "🕘 تاریخچه" in texts(bot.bot._main_keyboard("fa", admin=True))


async def test_history_callbacks_are_routed_to_the_menu(bot):
    await bot.bot._on_callback(FakeCallback("h:p:0", 7))
    assert bot.menu.callbacks == [(b"h:p:0", 7)]


async def test_unknown_users_history_callbacks_are_ignored(bot):
    await bot.bot._on_callback(FakeCallback("h:p:0", 999))
    assert bot.menu.callbacks == []


async def test_ban_clears_history(bot):
    await bot.db.add_download(7, 1, "ab" * 20, "magnet", "magnet:?xt=urn:btih:" + "ab" * 20,
                              None, 50)
    await bot.bot._apply(1, "en", "ban", Target(7))
    assert await bot.db.count_downloads(7) == 0


class FakeSearchMenu:
    def __init__(self):
        self.opened, self.callbacks, self.queries, self.ended = [], [], [], []
        self.waiting = False

    def awaiting_query(self, user_id):
        return self.waiting

    async def open(self, chat_id, user):
        self.opened.append(user.id)

    async def on_query(self, event, user, text):
        self.queries.append(text)

    async def on_callback(self, event, user):
        self.callbacks.append(event.data)

    async def end(self, user_id):
        self.ended.append(user_id)


class FakeSearchAdmin:
    def __init__(self):
        self.callbacks = []

    async def open(self, chat_id, lang):
        pass

    async def on_callback(self, event, lang):
        self.callbacks.append(event.data)


@pytest.fixture
async def sbot(bot):
    bot.bot.search_menu = FakeSearchMenu()
    bot.bot.search_admin = FakeSearchAdmin()
    return bot


def test_keyboard_has_search_and_admin_sites(sbot):
    user_rows = texts(sbot.bot._main_keyboard("en", admin=False))
    admin_rows = texts(sbot.bot._main_keyboard("en", admin=True))
    assert "🔎 Search" in user_rows and "🔌 Search sites" not in user_rows
    assert "🔌 Search sites" in admin_rows


async def test_search_callbacks_are_routed(sbot):
    await sbot.bot._on_callback(FakeCallback("s:abc:p:1", 7))
    assert sbot.bot.search_menu.callbacks == [b"s:abc:p:1"]
    await sbot.bot._on_callback(FakeCallback("sa:p:0", 7))  # not admin: ignored
    assert sbot.bot.search_admin.callbacks == []
    await sbot.db.set_status(1, AUTHORIZED)
    await sbot.bot._on_callback(FakeCallback("sa:p:0", 1))
    assert sbot.bot.search_admin.callbacks == [b"sa:p:0"]
