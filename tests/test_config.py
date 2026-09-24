import pytest

from ttt.config import MIB, ConfigError, load_config

BASE = {"BOT_TOKEN": "t", "ADMIN_ID": "1", "API_ID": "2", "API_HASH": "h"}


def test_defaults():
    cfg = load_config(BASE)
    assert cfg.part_size == 1950 * MIB
    assert ".exe" in cfg.blocked_extensions
    assert cfg.cleanup_delay == 60


@pytest.mark.parametrize("override", [
    {"BOT_TOKEN": ""}, {"ADMIN_ID": "abc"}, {"PART_SIZE_MB": "2001"}, {"MAX_ACTIVE_DOWNLOADS": "0"},
])
def test_invalid(override):
    with pytest.raises(ConfigError):
        load_config({**BASE, **override})


def test_history_defaults_and_limits():
    cfg = load_config(BASE)
    assert (cfg.history_downloads, cfg.history_days) == (50, 30)
    with pytest.raises(ConfigError):
        load_config({**BASE, "HISTORY_DAYS": "0"})


def test_search_defaults():
    cfg = load_config(BASE)
    assert (cfg.search_url, cfg.search_session_min, cfg.history_searches) == (
        "http://search:8080", 10, 20)
    with pytest.raises(ConfigError):
        load_config({**BASE, "SEARCH_URL": "file:///etc/passwd"})
