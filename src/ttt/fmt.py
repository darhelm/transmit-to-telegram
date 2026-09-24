"""Human-readable sizes, durations and progress bars."""

from __future__ import annotations

import html
import math

from .i18n import t

_UNITS = ("B", "KB", "MB", "GB", "TB")


def size(n: float) -> str:
    n = float(max(n, 0))
    for unit in _UNITS:
        if n < 1024 or unit == _UNITS[-1]:
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.2f} {unit}"
        n /= 1024
    raise AssertionError("unreachable")


def duration(seconds: float | None, lang: str | None) -> str:
    if seconds is None or math.isinf(seconds) or math.isnan(seconds):
        return t(lang, "unknown")
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return t(lang, "dur_s", s=seconds)
    minutes = math.ceil(seconds / 60)
    if minutes < 60:
        return t(lang, "dur_m", m=minutes)
    return t(lang, "dur_h", h=minutes // 60, m=minutes % 60)


def bar(fraction: float, width: int = 12) -> str:
    fraction = min(max(fraction, 0.0), 1.0)
    filled = int(round(fraction * width))
    return "▓" * filled + "░" * (width - filled)


def esc(text: object) -> str:
    return html.escape(str(text), quote=False)
