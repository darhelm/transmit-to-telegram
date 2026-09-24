"""Search menus rendered as (text, buttons). Pure: no Telegram calls."""

from __future__ import annotations

import html
import time
from urllib.parse import urlsplit

from telethon import Button

from .. import fmt
from ..i18n import t
from .client import Hit

PER_PAGE = 10
CATEGORIES = ("anime", "movies", "tv", "music", "games", "software", "books")
NAME_IN_LIST = 70
NAME_IN_CARD = 300
_BIDI = dict.fromkeys(map(ord, "‪‫‬‭‮⁦⁧⁨⁩"))


def _cb(sid: str, *parts) -> bytes:
    return ":".join(("s", sid, *map(str, parts))).encode()


def short(name: str, limit: int) -> str:
    name = name.translate(_BIDI)
    if len(name) > limit:
        name = name[: limit - 1] + "…"
    return fmt.esc(name)


def site_of(hit: Hit) -> str:
    host = urlsplit(hit.engine_url or hit.desc_link).hostname or hit.plugin
    return short(host.removeprefix("www."), 40)


def _pages(count: int) -> int:
    return max(1, -(-count // PER_PAGE))


def page_numbers(page: int, pages: int) -> list[int | None]:
    """Page buttons: all when few; otherwise first, last and neighbours with gaps (None)."""
    if pages <= 5:  # with « and », 5 numbers keep the row within Telegram's 8 buttons
        return list(range(pages))
    wanted = sorted({0, pages - 1, page - 1, page, page + 1} & set(range(pages)))
    out: list[int | None] = []
    for n in wanted:
        if out and n - out[-1] > 1:
            out.append(None)
        out.append(n)
    return out


def category_menu(sid: str, lang, adult_enabled: bool):
    names = [*CATEGORIES, "adult"] if adult_enabled else list(CATEGORIES)
    buttons = [Button.inline(t(lang, f"cat_{c}"), _cb(sid, "cat", c)) for c in names]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    rows.append([Button.inline(t(lang, "cat_all"), _cb(sid, "cat", "all"))])
    rows.append([Button.inline(t(lang, "btn_cancel"), _cb(sid, "x"))])
    return t(lang, "search_pick_category"), rows


def ask_query(sid: str, lang, category: str):
    return (t(lang, "search_ask_query", category=t(lang, f"cat_{category}")),
            [[Button.inline(t(lang, "btn_categories"), _cb(sid, "again")),
              Button.inline(t(lang, "btn_cancel"), _cb(sid, "x"))]])


def searching(lang, query: str):
    return t(lang, "search_running", query=short(query, 60)), None


def results(sid: str, lang, category: str, query: str, hits: list[Hit], page: int):
    pages = _pages(len(hits))
    page = min(max(page, 0), pages - 1)
    start = page * PER_PAGE
    lines = [t(lang, "search_results_title", query=short(query, 60),
               category=t(lang, f"cat_{category}"), count=len(hits), page=page + 1,
               pages=pages), ""]
    numbers = []
    for index, h in enumerate(hits[start:start + PER_PAGE], start=start):
        size = fmt.size(h.size) if h.size >= 0 else "?"
        lines.append(f"{index + 1}. {short(h.name, NAME_IN_LIST)}\n"
                     f"      {size} · 🌱 {h.seeds} · {site_of(h)}")
        numbers.append(Button.inline(str(index + 1), _cb(sid, "o", index)))
    rows = [numbers[i:i + 5] for i in range(0, len(numbers), 5)]
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(Button.inline("«", _cb(sid, "p", page - 1)))
        for n in page_numbers(page, pages):
            if n is None:
                continue
            label = f"·{n + 1}·" if n == page else str(n + 1)
            nav.append(Button.inline(label, _cb(sid, "p", n)))
        if page < pages - 1:
            nav.append(Button.inline("»", _cb(sid, "p", page + 1)))
        rows.append(nav)
    rows.append([Button.inline(t(lang, "btn_search_again"), _cb(sid, "again")),
                 Button.inline(t(lang, "btn_cancel"), _cb(sid, "x"))])
    return "\n".join(lines), rows


def _date(ts: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts)) if ts > 0 else "—"


def card(sid: str, lang, hit: Hit, index: int):
    site = site_of(hit)
    page = (f'<a href="{html.escape(hit.desc_link, quote=True)}">'
            f'{t(lang, "search_open_page", site=site)}</a>') if hit.desc_link else ""
    text = t(lang, "search_card", name=short(hit.name, NAME_IN_CARD),
             size=fmt.size(hit.size) if hit.size >= 0 else "?", seeds=hit.seeds,
             leech=hit.leech, date=_date(hit.pub_date), site=site, page=page)
    return text, [[Button.inline(t(lang, "btn_download"), _cb(sid, "d", index))],
                  [Button.inline(t(lang, "btn_back_results"), _cb(sid, "b")),
                   Button.inline(t(lang, "btn_cancel"), _cb(sid, "x"))]]


def too_large_buttons(sid: str, lang):
    return [[Button.inline(t(lang, "btn_back_results"), _cb(sid, "b"))],
            [Button.inline(t(lang, "btn_main_menu"), _cb(sid, "home"))]]


def too_large(sid: str, lang):
    return t(lang, "err_too_large"), too_large_buttons(sid, lang)


def _retry(sid: str, lang):
    return [[Button.inline(t(lang, "btn_search_again"), _cb(sid, "again")),
             Button.inline(t(lang, "btn_cancel"), _cb(sid, "x"))]]


def nothing_found(sid: str, lang, query: str):
    return t(lang, "search_nothing", query=short(query, 60)), _retry(sid, lang)


def unavailable(sid: str, lang):
    return t(lang, "search_unavailable"), _retry(sid, lang)


def expired(lang):
    return t(lang, "search_expired"), [[Button.inline(t(lang, "btn_search_again"), b"s:new")]]
