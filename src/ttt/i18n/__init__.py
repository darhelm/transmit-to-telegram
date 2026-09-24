"""Translated strings. Each language is a flat JSON file of key -> template."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

LANGS = ("en", "fa")
DEFAULT_LANG = "en"
_DIR = Path(__file__).parent


@cache
def _table(lang: str) -> dict[str, str]:
    return json.loads((_DIR / f"{lang}.json").read_text(encoding="utf-8"))


def t(lang: str | None, key: str, **kwargs) -> str:
    table = _table(lang if lang in LANGS else DEFAULT_LANG)
    template = table.get(key) or _table(DEFAULT_LANG)[key]
    return template.format(**kwargs) if kwargs else template


def variants(key: str) -> set[str]:
    """The text of ``key`` in every language (to recognize reply-keyboard buttons)."""
    return {t(lang, key) for lang in LANGS}
