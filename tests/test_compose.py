"""The search container must never get the bot's secrets or data."""

from pathlib import Path

import yaml

COMPOSE = yaml.safe_load((Path(__file__).parents[1] / "docker-compose.yml").read_text())


def test_search_has_no_secrets_data_or_ports():
    search = COMPOSE["services"]["search"]
    assert "env_file" not in search
    assert "volumes" not in search
    assert "ports" not in search
    for value in search.get("environment", {}).values():
        assert "TOKEN" not in str(value) and "HASH" not in str(value)


def test_search_is_locked_down():
    search = COMPOSE["services"]["search"]
    assert search["read_only"] is True
    assert search["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in search["security_opt"]
    assert search["user"] == "10002:10002"
    assert "mem_limit" in search and "pids_limit" in search


def test_networks():
    assert COMPOSE["networks"]["search-internal"]["internal"] is True
    assert set(COMPOSE["services"]["search"]["networks"]) == {"search-internal", "search-egress"}
    assert "search-internal" in COMPOSE["services"]["bot"]["networks"]
    assert "search-egress" not in COMPOSE["services"]["bot"]["networks"]


def test_search_has_an_init_process_to_reap_killed_plugins():
    assert COMPOSE["services"]["search"].get("init") is True
