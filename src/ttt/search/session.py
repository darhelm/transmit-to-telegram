"""In-memory search sessions: one per user, forgotten after an idle timeout."""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field

from .client import Hit


@dataclass(eq=False)
class SearchSession:
    id: str
    user_id: int
    chat_id: int
    lang: str | None
    category: str | None = None
    query: str | None = None
    state: str = "category"  # category | query | searching | results
    hits: list[Hit] = field(default_factory=list)
    page: int = 0
    msg_id: int | None = None  # the menu message, edited in place
    extra_msgs: list[int] = field(default_factory=list)  # user's query etc., deleted at the end
    touched: float = field(default_factory=time.time)

    def touch(self) -> None:
        self.touched = time.time()


class SessionStore:
    def __init__(self, ttl: float):
        self._ttl = ttl
        self._by_user: dict[int, SearchSession] = {}

    def new(self, user_id: int, chat_id: int, lang: str | None):
        replaced = self._by_user.get(user_id)
        session = SearchSession(secrets.token_hex(4), user_id, chat_id, lang)
        self._by_user[user_id] = session
        return session, replaced

    def current(self, user_id: int) -> SearchSession | None:
        return self._by_user.get(user_id)

    def get(self, user_id: int, sid: str) -> SearchSession | None:
        session = self._by_user.get(user_id)
        return session if session is not None and session.id == sid else None

    def end(self, user_id: int) -> SearchSession | None:
        return self._by_user.pop(user_id, None)

    def expired(self, now: float) -> list[SearchSession]:
        gone = [s for s in self._by_user.values() if now - s.touched > self._ttl]
        for session in gone:
            del self._by_user[session.user_id]
        return gone
