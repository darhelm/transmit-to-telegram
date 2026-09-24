import re
import string

from ttt import fmt
from ttt.i18n import LANGS, _table, t


def test_languages_have_same_keys_and_placeholders():
    base = _table("en")
    for lang in LANGS:
        table = _table(lang)
        assert set(table) == set(base), lang
        for key, text in table.items():
            fields = {f for _, f, _, _ in string.Formatter().parse(text) if f}
            expected = {f for _, f, _, _ in string.Formatter().parse(base[key]) if f}
            assert fields == expected, (lang, key)


def test_html_is_balanced():
    for lang in LANGS:
        for key, text in _table(lang).items():
            for tag in ("b", "code"):
                assert len(re.findall(f"<{tag}>", text)) == len(re.findall(f"</{tag}>", text)), key


def test_fallback_and_format():
    assert t("xx", "cancelled") == t("en", "cancelled")
    assert "3" in t("fa", "dur_m", m=3)


def test_formatters():
    assert fmt.size(512) == "512 B"
    assert fmt.size(1536 * 1024 * 1024) == "1.50 GB"
    assert fmt.duration(None, "en") == "unknown"
    assert fmt.duration(30, "en") == "30 s"
    assert fmt.duration(61, "en") == "2 min"
    assert fmt.duration(3 * 3600 + 60, "en") == "3 h 1 min"
    assert fmt.bar(0.5, 4) == "▓▓░░"
    assert fmt.esc("<a&b>") == "&lt;a&amp;b&gt;"
