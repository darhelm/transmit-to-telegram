"""Admin-controlled search settings, stored in SQLite."""

from __future__ import annotations

import json

from ..db import Database

DISABLED_KEY = "search_disabled_plugins"
ADULT_KEY = "search_adult_enabled"
STATES_KEY = "search_plugin_states"


class SearchSettings:
    def __init__(self, db: Database):
        self._db = db

    async def _json(self, key: str, default):
        raw = await self._db.get_setting(key)
        try:
            return json.loads(raw) if raw else default
        except ValueError:
            return default

    async def disabled(self) -> set[str]:
        value = await self._json(DISABLED_KEY, [])
        return {str(v) for v in value} if isinstance(value, list) else set()

    async def toggle(self, plugin_id: str) -> bool:
        disabled = await self.disabled()
        disabled ^= {plugin_id}
        await self._db.set_setting(DISABLED_KEY, json.dumps(sorted(disabled)))
        return plugin_id in disabled

    async def adult(self) -> bool:
        return await self._db.get_setting(ADULT_KEY) != "0"  # on unless turned off

    async def set_adult(self, on: bool) -> None:
        await self._db.set_setting(ADULT_KEY, "1" if on else "0")

    async def states(self) -> dict:
        value = await self._json(STATES_KEY, {})
        return value if isinstance(value, dict) else {}

    async def save_states(self, states: dict) -> None:
        await self._db.set_setting(STATES_KEY, json.dumps(states))
