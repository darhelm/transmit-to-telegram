import types

import pytest

from ttt.db import AUTHORIZED, Database, DownloadEntry, User
from ttt.history_menu import PER_PAGE, HistoryMenu, render_entry, render_list

HASH = "c9e15763f722f23e98a29decdfae341b98d53056"


def entry(i=1, name="Show", size=1024, outcome="sent", created_at=1_727_136_000):
    return DownloadEntry(i, 7, created_at, 1, name, size, HASH, "magnet",
                         f"magnet:?xt=urn:btih:{HASH}", None, outcome)


def labels(buttons):
    return [b.text for row in buttons for b in row]


def datas(buttons):
    # Telethon 1.45: inline buttons keep their callback data on .type
    return [b.type.data.decode() for row in buttons for b in row]


def test_list_page_numbers_and_navigation():
    entries = [entry(i) for i in range(1, PER_PAGE + 1)]
    text, buttons = render_list(entries, total=25, page=0, lang="en")
    assert "page 1/3" in text and text.count("Show") == PER_PAGE
    assert "h:e:1:0" in datas(buttons) and "h:p:1" in datas(buttons)
    assert "h:p:-1" not in datas(buttons)
    assert "h:c:0" in datas(buttons) and "h:x" in datas(buttons)


def test_empty_list():
    text, buttons = render_list([], total=0, page=0, lang="fa")
    assert "هنوز" in text and datas(buttons) == ["h:p:0", "h:s:0", "h:x"]


@pytest.mark.parametrize("name", ["<b>x</b><script>", "ن" * 5000, None])
def test_hostile_or_missing_names_are_escaped_and_short(name):
    text, _ = render_list([entry(name=name)], total=1, page=0, lang="en")
    assert "<script>" not in text and "<b>x</b>" not in text
    assert len(text) < 1000
    card, buttons = render_entry(entry(name=name, size=None, outcome="running"), 0, "en")
    assert "<script>" not in card and len(card) < 1500
    assert "h:a:1" in datas(buttons) and "h:p:0" in datas(buttons)


class FakeEvent:
    not_modified = False  # set True to mimic Telegram rejecting an identical edit

    def __init__(self, data, chat_id=7):
        self.data = data.encode()
        self.chat_id = chat_id
        self.message_id = 500
        self.edits, self.answers, self.deleted = [], [], False

    async def edit(self, text, buttons=None, **kwargs):
        if self.not_modified:
            from telethon import errors
            raise errors.MessageNotModifiedError(request=None)
        self.edits.append((text, buttons))

    async def answer(self, text=None, alert=False):
        self.answers.append((text, alert))

    async def delete(self):
        self.deleted = True


class FakeClient:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))
        return types.SimpleNamespace(id=900 + len(self.sent))


class FakeJobs:
    def __init__(self):
        self.calls = []

    async def submit(self, user_id, chat_id, lang, msg_id, get_source):
        self.calls.append((user_id, chat_id, lang, msg_id, get_source))


@pytest.fixture
async def menu(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    await db.open()
    await db.set_status(7, AUTHORIZED)
    await db.set_status(8, AUTHORIZED)
    ns = types.SimpleNamespace(db=db, client=FakeClient(), jobs=FakeJobs())
    ns.menu = HistoryMenu(db, ns.client, ns.jobs, 5_000_000)
    ns.alice = User(7, "alice", "Alice", "en", AUTHORIZED)
    ns.bob = User(8, "bob", "Bob", "en", AUTHORIZED)
    yield ns
    await db.close()


async def add(ns, user_id, name="Show"):
    entry_id = await ns.db.add_download(user_id, 1, HASH, "magnet",
                                        f"magnet:?xt=urn:btih:{HASH}", None, 50)
    await ns.db.describe_download(entry_id, name, 1024)
    return entry_id


async def test_open_sends_first_page(menu):
    await add(menu, 7)
    await menu.menu.open(7, menu.alice)
    ((chat, text, kwargs),) = menu.client.sent
    assert chat == 7 and "page 1/1" in text and kwargs["buttons"]


async def test_download_again_submits_a_normal_job(menu):
    entry_id = await add(menu, 7)
    await menu.menu.on_callback(FakeEvent(f"h:a:{entry_id}"), menu.alice)
    ((user_id, chat_id, lang, msg_id, get_source),) = menu.jobs.calls
    assert (user_id, chat_id, lang) == (7, 7, "en")
    assert msg_id == 901  # the "🔁 Show" anchor message the bot just posted
    assert menu.client.sent[0][1] == "🔁 Show"
    assert (await get_source()).info_hash == HASH


async def test_other_users_entries_are_invisible(menu):
    entry_id = await add(menu, 7)
    for data in (f"h:e:{entry_id}:0", f"h:a:{entry_id}"):
        event = FakeEvent(data, chat_id=8)
        await menu.menu.on_callback(event, menu.bob)
        assert event.answers == [("That entry no longer exists.", True)]
        assert event.edits == []
    assert menu.jobs.calls == []


@pytest.mark.parametrize("data", ["h:e:abc:0", "h:a:", "h:zz", "h:p:x", "h:e:1"])
async def test_malformed_callbacks_are_ignored(menu, data):
    event = FakeEvent(data)
    await menu.menu.on_callback(event, menu.alice)
    assert menu.jobs.calls == [] and event.edits == []
    assert len(event.answers) == 1


async def test_clear_asks_first_then_clears_only_own(menu):
    await add(menu, 7)
    await add(menu, 8)
    ask = FakeEvent("h:c:0")
    await menu.menu.on_callback(ask, menu.alice)
    assert "can't be undone" in ask.edits[0][0]
    assert await menu.db.count_downloads(7) == 1
    await menu.menu.on_callback(FakeEvent("h:cy"), menu.alice)
    assert await menu.db.count_downloads(7) == 0 and await menu.db.count_downloads(8) == 1


async def test_close_deletes_the_message(menu):
    event = FakeEvent("h:x")
    await menu.menu.on_callback(event, menu.alice)
    assert event.deleted


@pytest.mark.parametrize("name", ["[Free upgrade](https://evil.example) **x**", "<b>x</b>",
                                  "ن" * 5000])
async def test_download_again_anchor_is_escaped_and_short(menu, name):
    entry_id = await add(menu, 7, name=name)
    await menu.menu.on_callback(FakeEvent(f"h:a:{entry_id}"), menu.alice)
    ((_, text, kwargs),) = menu.client.sent
    assert kwargs.get("parse_mode") == "html"  # never Telethon's default Markdown
    assert "<b>" not in text and len(text) < 1000


async def test_repeated_tap_with_unchanged_content_is_not_an_error(menu):
    await add(menu, 7)
    event = FakeEvent("h:p:0")
    event.not_modified = True
    await menu.menu.on_callback(event, menu.alice)  # must not raise
    assert event.answers == [(None, False)]


from ttt.db import SearchEntry  # noqa: E402
from ttt.history_menu import render_searches  # noqa: E402


def test_tabs_on_both_lists():
    _, dl = render_list([entry(1)], total=1, page=0, lang="en")
    _, se = render_searches([SearchEntry(3, 7, 1_727_136_000, "anime", "frieren")], 1, 0, "en")
    for buttons in (dl, se):
        assert {"h:p:0", "h:s:0"} <= set(datas(buttons))
    assert "h:q:3" in datas(se)


@pytest.mark.parametrize("query", ["<script>x</script>", "ف" * 500])
def test_search_list_escapes_and_truncates(query):
    text, _ = render_searches([SearchEntry(3, 7, 1_727_136_000, "all", query)], 1, 0, "en")
    assert "<script>" not in text and len(text) < 1500


async def test_search_again_from_history(menu):
    reran = []

    async def rerun(chat_id, user, category, query):
        reran.append((chat_id, user.id, category, query))

    menu.menu = HistoryMenu(menu.db, menu.client, menu.jobs, 5_000_000, rerun_search=rerun)
    mine = await menu.db.add_search(7, "anime", "frieren", 20)
    theirs = await menu.db.add_search(8, "all", "secret", 20)
    await menu.menu.on_callback(FakeEvent(f"h:q:{mine}"), menu.alice)
    assert reran == [(7, 7, "anime", "frieren")]
    event = FakeEvent(f"h:q:{theirs}")
    await menu.menu.on_callback(event, menu.alice)
    assert reran == [(7, 7, "anime", "frieren")] and event.answers[0][1] is True


async def test_clear_texts_mention_searches_and_keep_returns_to_the_same_tab(menu):
    await menu.db.add_search(7, "all", "x", 20)
    _, buttons = render_searches(await menu.db.list_searches(7, 0, 10), 1, 0, "en")
    assert "h:c:0:s" in datas(buttons)
    ask = FakeEvent("h:c:0:s")
    await menu.menu.on_callback(ask, menu.alice)
    text, keep = ask.edits[0]
    assert "searches" in text and "h:s:0" in datas(keep)
