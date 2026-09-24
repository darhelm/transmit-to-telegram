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
