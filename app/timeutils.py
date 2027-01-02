"""UTC helpers. The database stores times as ISO-8601 UTC text like 2026-01-09T04:59:00Z."""

from datetime import UTC, datetime


def utc_now() -> datetime:
    return datetime.now(UTC)


def to_iso_utc(dt: datetime) -> str:
    if dt.utcoffset() is None:
        raise ValueError("refusing to store a naive datetime")
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso_utc(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
