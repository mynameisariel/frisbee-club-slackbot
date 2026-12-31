"""Load and validate settings from environment variables.

`load_config` takes a plain mapping (usually `os.environ`) so tests can pass a dict
instead of touching the real environment.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


class ConfigError(Exception):
    """A required setting is missing or invalid."""


@dataclass(frozen=True)
class Config:
    # repr=False keeps tokens out of logs and tracebacks if a Config is ever printed.
    slack_bot_token: str = field(repr=False)
    slack_app_token: str = field(repr=False)
    admin_user_ids: frozenset[str]
    club_timezone: ZoneInfo
    quiet_hours_start: time
    quiet_hours_end: time
    db_path: Path
    log_level: str

    def is_admin(self, user_id: str) -> bool:
        return user_id in self.admin_user_ids


def load_config(env: Mapping[str, str]) -> Config:
    quiet_start = _parse_time(env, "QUIET_HOURS_START", "21:00")
    quiet_end = _parse_time(env, "QUIET_HOURS_END", "09:00")
    if quiet_start == quiet_end:
        raise ConfigError("QUIET_HOURS_START and QUIET_HOURS_END must differ")

    log_level = env.get("LOG_LEVEL", "INFO").strip().upper()
    if log_level not in LOG_LEVELS:
        raise ConfigError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}")

    return Config(
        slack_bot_token=_require_token(env, "SLACK_BOT_TOKEN", "xoxb-"),
        slack_app_token=_require_token(env, "SLACK_APP_TOKEN", "xapp-"),
        admin_user_ids=_parse_user_ids(env.get("ADMIN_USER_IDS", "")),
        club_timezone=_parse_timezone(env.get("CLUB_TIMEZONE", "America/Toronto")),
        quiet_hours_start=quiet_start,
        quiet_hours_end=quiet_end,
        db_path=Path(env.get("DB_PATH", "bot.db").strip() or "bot.db"),
        log_level=log_level,
    )


def _require_token(env: Mapping[str, str], name: str, prefix: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ConfigError(f"{name} is not set (see .env.example)")
    if not value.startswith(prefix):
        # value should be a secret
        raise ConfigError(f"{name} should start with {prefix!r}")
    return value


def _parse_user_ids(raw: str) -> frozenset[str]:
    ids = {part.strip() for part in raw.split(",") if part.strip()}
    for user_id in ids:
        # Slack member IDs look like U012ABCDEF (or W… on Enterprise Grid).
        if not (user_id[0] in "UW" and user_id.isalnum() and user_id.isupper()):
            raise ConfigError(f"ADMIN_USER_IDS has an invalid Slack member ID: {user_id!r}")
    return frozenset(ids)


def _parse_timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError(f"CLUB_TIMEZONE {name!r} is not a known time zone") from exc


def _parse_time(env: Mapping[str, str], name: str, default: str) -> time:
    raw = env.get(name, default).strip() or default
    try:
        return time.fromisoformat(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must look like HH:MM, got {raw!r}") from exc
