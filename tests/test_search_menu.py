import base64
import types

import pytest

from ttt.db import AUTHORIZED, Database, User
from ttt.search import views
from ttt.search.client import Hit, SearchUnavailable
from ttt.search.menu import SearchMenu
from ttt.search.session import SessionStore
from ttt.search.settings import SearchSettings
from ttt.torrent.validate import InvalidTorrent

MAGNET = "magnet:?xt=urn:btih:" + "a" * 40


def hit(i=0, link=MAGNET, size=1024, plugin="nyaasi"):
    return Hit(f"Show {i}", size, 5, 1, link, "https://nyaa.si/view/1", 1700000000,
               "https://nyaa.si", plugin, None)


class FakeTelegram:
    def __init__(self):
        self.sent, self.edits, self.deleted = [], {}, []
        self._next = 100

    async def send_message(self, chat_id, text, **kw):
        self._next += 1
        self.sent.append((self._next, text, kw.get("buttons")))
        return types.SimpleNamespace(id=self._next)

    async def edit_message(self, chat_id, msg_id, text, **kw):
        self.edits[msg_id] = (text, kw.get("buttons"))

    async def delete_messages(self, chat_id, ids):
        self.deleted.extend(ids)


class FakeSearch:
    def __init__(self, hits=None, fail=False, resolve=None):
        self.hits, self.fail, self.resolved = hits or [], fail, resolve
        self.calls = []

    async def search(self, category, query, disabled, adult):
        self.calls.append((category, query, disabled, adult))
        if self.fail:
            raise SearchUnavailable("down")
        return self.hits, 3, 0

    async def resolve(self, plugin, link):
        if self.resolved is None:
            raise LookupError(plugin)
        return self.resolved


class FakeJobs:
    def __init__(self):
        self.calls = []

    async def submit(self, user_id, chat_id, lang, msg_id, get_source, too_large_buttons=None):
        self.calls.append(types.SimpleNamespace(user_id=user_id, msg_id=msg_id,
                                                get_source=get_source,
                                                buttons=too_large_buttons))


class FakeStorage:
    def __init__(self, capacity=10**12):
        self.capacity = capacity

    async def snapshot(self):
        return types.SimpleNamespace(capacity=self.capacity)


class Event:
    def __init__(self, data, chat_id=7, event_id=1):
        self.data = data.encode() if isinstance(data, str) else data
        self.chat_id, self.id = chat_id, event_id
        self.answers, self.edits = [], []

    async def answer(self, text=None, alert=False):
        self.answers.append((text, alert))

    async def edit(self, text, buttons=None, **kw):
        self.edits.append((text, buttons))

    async def respond(self, text, **kw):
        return types.SimpleNamespace(id=999)


@pytest.fixture
async def env(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    await db.open()
    await db.set_status(7, AUTHORIZED)
    ns = types.SimpleNamespace(db=db, tg=FakeTelegram(),
                               search=FakeSearch([hit(i) for i in range(12)]),
                               jobs=FakeJobs(), storage=FakeStorage(), store=SessionStore(600),
                               settings=SearchSettings(db), fetched=[])

    async def fetch(url, max_bytes):
        ns.fetched.append(url)
        raise InvalidTorrent()

    ns.menu = SearchMenu(db, ns.tg, ns.search, ns.jobs, ns.storage, ns.store, ns.settings,
                         history_keep=20, max_torrent_bytes=5_000_000, fetch=fetch)
    ns.user = User(7, "alice", "Alice", "en", AUTHORIZED)
    yield ns
    await db.close()


def cb(env, action):
    return Event(f"s:{env.store.current(7).id}:{action}")


async def to_results(env, category="anime", query="frieren"):
    await env.menu.open(7, env.user)
    await env.menu.on_callback(cb(env, f"cat:{category}"), env.user)
    assert env.menu.awaiting_query(7)
    await env.menu.on_query(Event(b"", event_id=50), env.user, query)
    return env.store.current(7)


async def test_full_flow_records_history_and_shows_results(env):
    session = await to_results(env)
    assert env.search.calls == [("anime", "frieren", set(), True)]
    text, _ = env.tg.edits[session.msg_id]
    assert "page 1/2" in text
    assert env.menu.awaiting_query(7)  # typing another name searches again
    (entry,) = await env.db.list_searches(7, 0, 10)
    assert (entry.category, entry.query) == ("anime", "frieren")


async def test_query_is_cleaned_before_search_and_storage(env):
    await to_results(env, query="  a\x00b  " + "x" * 500)
    (_, query, _, _), = env.search.calls
    assert query.startswith("a b") and len(query) == 200


async def test_paging_opening_and_back(env):
    session = await to_results(env)
    await env.menu.on_callback(cb(env, "p:1"), env.user)
    assert "page 2/2" in env.tg.edits[session.msg_id][0]
    await env.menu.on_callback(cb(env, "o:11"), env.user)
    assert "Show 11" in env.tg.edits[session.msg_id][0]
    await env.menu.on_callback(cb(env, "b"), env.user)
    assert "page 2/2" in env.tg.edits[session.msg_id][0]


async def test_download_magnet_hands_off_to_jobs(env):
    await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    (call,) = env.jobs.calls
    assert call.user_id == 7 and env.tg.sent[-1][1] == "⬇️ Show 0"
    assert (await call.get_source()).kind == "magnet"
    assert [b.type.data for row in call.buttons for b in row][0].endswith(b":b")


async def test_download_via_plugin_resolve_torrent_bytes(env, make_torrent):
    data, info_hash = make_torrent()
    env.search.hits = [hit(0, link="https://site.example/t/1")]
    env.search.resolved = {"torrent_b64": base64.b64encode(data).decode()}
    await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    assert (await env.jobs.calls[0].get_source()).info_hash == info_hash


async def test_resolve_junk_ends_as_not_a_torrent(env):
    env.search.hits = [hit(0, link="https://site.example/t/1")]
    env.search.resolved = {"torrent_b64": "%%% not base64"}
    await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    with pytest.raises(InvalidTorrent):
        await env.jobs.calls[0].get_source()


async def test_unresolvable_plugin_falls_back_to_safe_fetch(env):
    env.search.hits = [hit(0, link="https://site.example/t/1.torrent")]
    await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    with pytest.raises(InvalidTorrent):
        await env.jobs.calls[0].get_source()
    assert env.fetched == ["https://site.example/t/1.torrent"]


async def test_reported_size_too_large_is_refused_before_download(env):
    env.storage.capacity = 100
    session = await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    text, buttons = env.tg.edits[session.msg_id]
    assert "too large" in text and env.jobs.calls == []
    assert [b.type.data.decode().rsplit(":", 1)[1] for row in buttons for b in row] == [
        "b", "home"]


async def test_unknown_reported_size_goes_to_the_exact_check(env):
    env.storage.capacity = 100
    env.search.hits = [hit(0, size=-1)]
    await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    assert len(env.jobs.calls) == 1


async def test_service_down(env):
    env.search.fail = True
    session = await to_results(env)
    assert "isn't available" in env.tg.edits[session.msg_id][0]


async def test_nothing_found(env):
    env.search.hits = []
    session = await to_results(env)
    assert "Nothing found" in env.tg.edits[session.msg_id][0]


@pytest.mark.parametrize("action", ["o:12", "o:-1", "o:x", "d:99", "p:abc", "cat:nope", "zz", ""])
async def test_forged_actions_are_ignored(env, action):
    session = await to_results(env)
    before = dict(env.tg.edits)
    event = cb(env, action)
    await env.menu.on_callback(event, env.user)
    assert env.tg.edits == before and env.jobs.calls == []
    assert len(event.answers) == 1 and env.store.current(7) is session


async def test_adult_category_rejected_when_off(env):
    await env.settings.set_adult(False)
    await env.menu.open(7, env.user)
    await env.menu.on_callback(cb(env, "cat:adult"), env.user)
    assert not env.menu.awaiting_query(7)


async def test_stale_session_buttons_say_expired(env):
    await env.menu.open(7, env.user)
    old = env.store.current(7).id
    await env.menu.open(7, env.user)  # replaces the first session
    event = Event(f"s:{old}:cat:anime")
    await env.menu.on_callback(event, env.user)
    assert event.edits and "expired" in event.edits[0][0]


async def test_cancel_and_main_menu_end_session_and_delete_messages(env):
    session = await to_results(env)
    await env.menu.on_callback(cb(env, "x"), env.user)
    assert env.store.current(7) is None
    assert session.msg_id in env.tg.deleted and 50 in env.tg.deleted  # the user's query too
    session = await to_results(env)
    await env.menu.on_callback(cb(env, "home"), env.user)
    assert env.store.current(7) is None and session.msg_id in env.tg.deleted


async def test_new_search_replaces_and_cleans_the_old_one(env):
    first = await to_results(env)
    await env.menu.open(7, env.user)
    assert first.msg_id in env.tg.deleted and env.store.current(7) is not first


async def test_expiry_deletes_messages(env):
    session = await to_results(env)
    session.touched -= 10_000
    await env.menu.expire_once()
    assert session.msg_id in env.tg.deleted and env.store.current(7) is None


async def test_rerun_from_history(env):
    await env.menu.start_search(7, env.user, "movies", "dune")
    assert env.search.calls == [("movies", "dune", set(), True)]


def test_views_used_by_menu_exist():
    assert callable(views.results) and callable(views.too_large_buttons)


async def test_no_site_searched_means_unavailable(env):
    async def none_searched(category, query, disabled, adult):
        return [], 0, 0

    env.search.search = none_searched
    session = await to_results(env)
    assert "isn't available" in env.tg.edits[session.msg_id][0]


async def test_display_failure_after_search_shows_unavailable(env):
    real_edit = env.tg.edit_message

    async def flaky(chat_id, msg_id, text, **kw):
        if "page 1/" in text:
            raise RuntimeError("MESSAGE_TOO_LONG")
        await real_edit(chat_id, msg_id, text, **kw)

    env.tg.edit_message = flaky
    session = await to_results(env)
    assert "isn't available" in env.tg.edits[session.msg_id][0]


async def test_typing_again_after_results_searches_again(env):
    await to_results(env, category="movies", query="dune")
    assert env.menu.awaiting_query(7)
    await env.menu.on_query(Event(b"", event_id=51), env.user, "dune part two")
    assert [c[:2] for c in env.search.calls] == [("movies", "dune"), ("movies", "dune part two")]


def test_menu_has_active():
    store = SessionStore(600)
    menu = SearchMenu(None, None, None, None, None, store, None, history_keep=1,
                      max_torrent_bytes=1)
    assert menu.active(7) is False
    store.new(7, 7, "en")
    assert menu.active(7) is True
