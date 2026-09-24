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
    def __init__(self):
        self.submitted = []

    def cancel_user(self, user_id):
        return False

    async def ephemeral(self, chat_id, msg_ids):
        pass

    async def submit(self, user_id, chat_id, lang, msg_id, get_source, too_large_buttons=None,
                     extra_msgs=()):
        self.submitted.append((msg_id, list(extra_msgs)))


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
        self.active_session = False

    def active(self, user_id):
        return self.active_session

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


class FakeMessage:
    def __init__(self, text, fwd=False):
        self.document = None
        self.media = None
        self.fwd_from = object() if fwd else None
        self.is_reply = False
        self.raw_text = text


class FakeMessageEvent:
    is_private = True

    def __init__(self, sender_id, text, fwd=False):
        self.sender_id = sender_id
        self.chat_id = sender_id
        self.id = 5
        self.raw_text = text
        self.message = FakeMessage(text, fwd)
        self.file = None
        self.responses = []

    async def get_sender(self):
        return None

    async def respond(self, text, **kw):
        self.responses.append(text)
        return types.SimpleNamespace(id=6)


@pytest.fixture
async def waiting(sbot):
    sbot.bot.search_menu.waiting = True
    sbot.bot.jobs.ephemeral = lambda *a, **k: _noop()
    sbot.bot.jobs.cancel_user = lambda user_id: sbot.cancelled.append(user_id) or True
    sbot.cancelled = []
    await sbot.db.set_status(1, AUTHORIZED)
    return sbot


async def _noop():
    return None


@pytest.mark.parametrize("sender,text", [
    (7, "📥 Send torrent"), (7, "🕘 History"), (1, "👥 Users"), (1, "🔌 Search sites"),
])
async def test_waiting_for_a_query_never_swallows_buttons(waiting, sender, text):
    await waiting.bot._on_message(FakeMessageEvent(sender, text))
    assert waiting.bot.search_menu.queries == []


async def test_waiting_for_a_query_never_swallows_admin_input(waiting):
    waiting.bot._admin_input = "allow"
    await waiting.bot._on_message(FakeMessageEvent(1, "42"))
    assert waiting.bot.search_menu.queries == []
    assert (await waiting.db.get_user(42)).status == AUTHORIZED


async def test_waiting_for_a_query_never_swallows_forwards(waiting):
    await waiting.bot._on_message(FakeMessageEvent(7, "hello", fwd=True))
    assert waiting.bot.search_menu.queries == []


async def test_plain_text_while_waiting_is_the_query(waiting):
    await waiting.bot._on_message(FakeMessageEvent(7, "frieren"))
    assert waiting.bot.search_menu.queries == ["frieren"]


async def test_cancel_closes_only_the_search_when_one_is_open(waiting):
    waiting.bot.search_menu.active_session = True
    await waiting.bot._on_message(FakeMessageEvent(7, "/cancel"))
    assert waiting.bot.search_menu.ended == [7] and waiting.cancelled == []
    waiting.bot.search_menu.active_session = False
    await waiting.bot._on_message(FakeMessageEvent(7, "/cancel"))
    assert waiting.cancelled == [7]


async def test_send_torrent_prompt_is_handed_to_the_next_download(bot):
    tap = FakeMessageEvent(7, "📥 Send torrent")
    await bot.bot._on_message(tap)
    link = FakeMessageEvent(7, "magnet:?xt=urn:btih:" + "a" * 40)
    link.id = 9
    await bot.bot._on_message(link)
    assert bot.bot.jobs.submitted == [(9, [5, 6])]  # tap 5 + the bot's prompt 6
    again = FakeMessageEvent(7, "magnet:?xt=urn:btih:" + "b" * 40)
    await bot.bot._on_message(again)
    assert bot.bot.jobs.submitted[-1][1] == []  # used once only


def test_welcome_mentions_search():
    from ttt.i18n import t
    assert "🔎 Search" in t("en", "welcome", delay="1 min")
    assert "🔎 جستجو" in t("fa", "welcome", delay="۱ دقیقه")
