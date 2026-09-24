import types

import pytest

from ttt.db import Database
from ttt.search.admin import SearchAdmin
from ttt.search.alerts import Alerts, changes, render
from ttt.search.client import PluginInfo, SearchUnavailable
from ttt.search.settings import SearchSettings


def info(pid, status="healthy", update=False, error=""):
    return PluginInfo(pid, pid.title(), f"https://{pid}.example", ("all",), False, status, 1.0,
                      error, update)


def test_first_poll_is_silent():
    events, state = changes({}, [info("a"), info("b", "failing")])
    assert events == [] and state["b"]["status"] == "failing"


def test_transitions():
    old = {"a": {"status": "healthy", "update": False},
           "b": {"status": "failing", "update": False},
           "c": {"status": "healthy", "update": False}}
    events, _ = changes(old, [info("a", "failing", error="timed out"), info("b"),
                              info("c", update=True)])
    assert [(kind, p.id) for kind, p in events] == [
        ("failing", "a"), ("recovered", "b"), ("update", "c")]


def test_unknown_after_service_restart_keeps_old_state():
    old = {"a": {"status": "failing", "update": True}}
    events, state = changes(old, [info("a", "unknown")])
    assert events == [] and state["a"] == {"status": "failing", "update": True}
    events, _ = changes(state, [info("a", "failing", update=True)])
    assert events == []  # no repeat alerts


def test_render_escapes_and_translates():
    text = render([("failing", info("a", error="<b>boom</b>"))], "fa")
    assert "&lt;b&gt;" in text and "از کار افتاد" in text


@pytest.fixture
async def env(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    await db.open()
    yield types.SimpleNamespace(db=db, settings=SearchSettings(db))
    await db.close()


class FakeSearch:
    def __init__(self, plugins, fail=False):
        self.list, self.fail, self.checked = plugins, fail, 0

    async def plugins(self):
        if self.fail:
            raise SearchUnavailable("down")
        return self.list

    async def healthcheck(self):
        self.checked += 1


async def test_alerts_poll_notifies_once_per_change(env):
    sent = []

    async def notify(text):
        sent.append(text)

    async def lang():
        return "en"

    search = FakeSearch([info("a")])
    alerts = Alerts(search, env.settings, notify, lang)
    await alerts.poll()  # first poll: silent
    search.list = [info("a", "failing", error="timed out")]
    await alerts.poll()
    await alerts.poll()  # unchanged: silent
    assert len(sent) == 1 and "stopped working" in sent[0]
    search.fail = True
    await alerts.poll()  # service down: no crash, no alert
    assert len(sent) == 1


class Tg:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((text, kw.get("buttons")))


class Ev:
    def __init__(self, data):
        self.data, self.chat_id = data.encode(), 1
        self.edits, self.answers = [], []

    async def edit(self, text, buttons=None, **kw):
        self.edits.append((text, buttons))

    async def answer(self, text=None, alert=False):
        self.answers.append((text, alert))


def datas(buttons):
    return [b.type.data.decode() for row in buttons for b in row]


async def test_admin_panel_toggle_adult_and_recheck(env):
    search = FakeSearch([info("nyaa"), info("tpb", "failing"), info("zzz", update=True)])
    tg = Tg()
    admin = SearchAdmin(tg, search, env.settings)
    await admin.open(1, "en")
    text, buttons = tg.sent[0]
    assert "working: 2" in text or "working: 1" in text
    assert "sa:t:0:0" in datas(buttons) and "sa:adult:0" in datas(buttons)
    await admin.on_callback(Ev("sa:t:1:0"), "en")  # sorted by name: Nyaa, Tpb, Zzz
    assert await env.settings.disabled() == {"tpb"}
    await admin.on_callback(Ev("sa:adult:0"), "en")
    assert await env.settings.adult() is False
    event = Ev("sa:check:0")
    await admin.on_callback(event, "en")
    assert search.checked == 1 and event.answers[0][1] is True


@pytest.mark.parametrize("data", ["sa:t:99:0", "sa:t:x:0", "sa:p:x", "sa:nope"])
async def test_admin_forged_callbacks_ignored(env, data):
    admin = SearchAdmin(Tg(), FakeSearch([info("a")]), env.settings)
    await admin.on_callback(Ev(data), "en")
    assert await env.settings.disabled() == set()


async def test_admin_panel_when_service_down(env):
    tg = Tg()
    await SearchAdmin(tg, FakeSearch([], fail=True), env.settings).open(1, "en")
    assert "isn't available" in tg.sent[0][0]
