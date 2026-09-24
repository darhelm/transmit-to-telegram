import pytest

from ttt.search import views
from ttt.search.client import Hit
from ttt.search.session import SessionStore


def hit(i=0, name="Frieren 01", size=1024, desc="https://nyaa.si/view/1"):
    return Hit(name, size, 10 - i, 1, "magnet:?xt=urn:btih:" + f"{i:040x}", desc, 1700000000,
               "https://nyaa.si", "nyaasi", f"{i:040x}")


def datas(buttons):
    return [b.type.data.decode() for row in buttons for b in row]


def texts(buttons):
    return [b.text for row in buttons for b in row]


def test_store_one_session_per_user_and_expiry():
    store = SessionStore(ttl=600)
    first, replaced = store.new(7, 7, "en")
    assert replaced is None
    second, replaced = store.new(7, 7, "en")
    assert replaced is first and store.current(7) is second
    assert store.get(7, first.id) is None and store.get(7, second.id) is second
    assert store.get(8, second.id) is None  # another user's session id
    second.touched -= 601
    assert store.expired(now=second.touched + 601 + 1) == [second]
    assert store.current(7) is None


def test_category_menu_hides_adult_when_off():
    _, on = views.category_menu("abc", "en", adult_enabled=True)
    _, off = views.category_menu("abc", "en", adult_enabled=False)
    assert "s:abc:cat:adult" in datas(on) and "s:abc:cat:adult" not in datas(off)
    assert "s:abc:cat:all" in datas(off) and "s:abc:x" in datas(off)


def test_results_page_numbers_and_nav():
    hits = [hit(i) for i in range(25)]
    text, buttons = views.results("abc", "en", "anime", "frieren", hits, page=1)
    assert "page 2/3" in text and "11. " in text and "20. " in text and "21. " not in text
    d = datas(buttons)
    assert "s:abc:o:10" in d and "s:abc:o:19" in d and "s:abc:o:20" not in d
    assert {"s:abc:p:0", "s:abc:p:2", "s:abc:again", "s:abc:x"} <= set(d)
    assert all(len(x.encode()) <= 64 for x in d)


@pytest.mark.parametrize("page,pages,expected", [
    (0, 1, [0]), (0, 3, [0, 1, 2]), (2, 5, [0, 1, 2, 3, 4]), (3, 7, [0, None, 2, 3, 4, None, 6]),
    (0, 10, [0, 1, None, 9]), (5, 10, [0, None, 4, 5, 6, None, 9]), (9, 10, [0, None, 8, 9]),
])
def test_page_numbers(page, pages, expected):
    assert views.page_numbers(page, pages) == expected


@pytest.mark.parametrize("name", ["<b>bold</b> [x](https://evil.example)", "ن" * 3000,
                                  "a‮b"])
def test_hostile_names_escaped_and_short(name):
    hits = [hit(i, name=name) for i in range(10)]
    text, _ = views.results("abc", "fa", "all", name, hits, 0)
    assert "<b>bold</b>" not in text and len(text) < 4096
    card, buttons = views.card("abc", "en", hit(0, name=name), 0)
    assert "<b>bold</b>" not in card and len(card) < 4096
    assert datas(buttons) == ["s:abc:d:0", "s:abc:b", "s:abc:x"]


def test_card_links_only_http_pages():
    text, _ = views.card("abc", "en", hit(0, desc='https://nyaa.si/view/1?a="x"'), 0)
    assert 'href="https://nyaa.si/view/1?a=&quot;x&quot;"' in text
    text, _ = views.card("abc", "en", hit(0, desc=""), 0)
    assert "href" not in text


def test_too_large_never_mentions_sizes():
    text, buttons = views.too_large("abc", "en")
    assert "too large" in text and "GB" not in text and "MB" not in text
    assert datas(buttons) == ["s:abc:b", "s:abc:home"]
    assert texts(views.too_large_buttons("abc", "fa")) == ["⬅️ بازگشت به نتایج", "🏠 منوی اصلی"]


def test_expired_offers_a_new_search():
    _, buttons = views.expired("en")
    assert datas(buttons) == ["s:new"]


def test_nav_row_never_exceeds_eight_buttons():
    for count in range(1, 400, 3):
        hits = [hit(i % 30) for i in range(count)]
        pages = -(-count // views.PER_PAGE)
        for page in range(pages):
            _, buttons = views.results("abc", "en", "all", "q", hits, page)
            assert all(len(row) <= 8 for row in buttons), (count, page)


def test_site_name_is_capped():
    h = Hit("n", 1, 1, 1, "magnet:?x", "https://" + "a" * 1000 + ".example/1", -1, "", "p",
            None)
    assert len(views.site_of(h)) <= 40
