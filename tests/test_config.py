from datetime import time
from pathlib import Path

import pytest

from app.config import ConfigError, load_config

BASE_ENV = {
    "SLACK_BOT_TOKEN": "xoxb-test",
    "SLACK_APP_TOKEN": "xapp-test",
}


def test_defaults():
    config = load_config(BASE_ENV)

    assert config.admin_user_ids == frozenset()
    assert config.club_timezone.key == "America/Toronto"
    assert config.quiet_hours_start == time(21, 0)
    assert config.quiet_hours_end == time(9, 0)
    assert config.db_path == Path("bot.db")
    assert config.log_level == "INFO"


def test_admin_ids_are_split_and_trimmed():
    config = load_config({**BASE_ENV, "ADMIN_USER_IDS": " U012ABC, U034DEF ,,"})

    assert config.admin_user_ids == {"U012ABC", "U034DEF"}
    assert config.is_admin("U012ABC")
    assert not config.is_admin("U999ZZZ")


def test_admin_email_instead_of_id_is_rejected():
    with pytest.raises(ConfigError, match="member ID"):
        load_config({**BASE_ENV, "ADMIN_USER_IDS": "someone@example.com"})


@pytest.mark.parametrize("name", ["SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"])
def test_missing_token_fails(name):
    env = {**BASE_ENV, name: ""}
    with pytest.raises(ConfigError, match=name):
        load_config(env)


def test_swapped_tokens_fail_without_leaking_the_value():
    env = {"SLACK_BOT_TOKEN": "xapp-secret-value", "SLACK_APP_TOKEN": "xapp-test"}
    with pytest.raises(ConfigError) as excinfo:
        load_config(env)

    assert "xoxb-" in str(excinfo.value)
    assert "secret-value" not in str(excinfo.value)


def test_tokens_hidden_from_repr():
    text = repr(load_config(BASE_ENV))
    assert "xoxb-test" not in text
    assert "xapp-test" not in text


def test_unknown_timezone_fails():
    with pytest.raises(ConfigError, match="CLUB_TIMEZONE"):
        load_config({**BASE_ENV, "CLUB_TIMEZONE": "Mars/Olympus_Mons"})


def test_bad_quiet_hours_fail():
    with pytest.raises(ConfigError, match="QUIET_HOURS_START"):
        load_config({**BASE_ENV, "QUIET_HOURS_START": "9pm"})


def test_equal_quiet_hours_fail():
    with pytest.raises(ConfigError, match="must differ"):
        load_config({**BASE_ENV, "QUIET_HOURS_START": "09:00", "QUIET_HOURS_END": "09:00"})


def test_bad_log_level_fails():
    with pytest.raises(ConfigError, match="LOG_LEVEL"):
        load_config({**BASE_ENV, "LOG_LEVEL": "LOUD"})
