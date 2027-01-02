"""Tests for the SQLite layer. Uses a real file in tmp_path so WAL mode is exercised."""

import sqlite3
from datetime import UTC, datetime

import pytest

from app.db.connection import connect, migrate
from app.db.tasks import create_task, get_task_by_message, target_counts
from app.models import CompletionRule, TaskDraft
from app.timeutils import from_iso_utc

NOW = datetime(2026, 1, 5, 15, 30, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    connection = connect(tmp_path / "test.db")
    migrate(connection)
    yield connection
    # Close it so Windows can delete the temp file afterwards.
    connection.close()


def make_draft(**overrides) -> TaskDraft:
    fields = {
        "description": "Sign the waiver",
        "deadline_utc": None,
        "target_user_ids": ("U1", "U2", "U3"),
        "completion_rule": CompletionRule.any_reaction(),
        "template": "waiver",
    }
    fields.update(overrides)
    return TaskDraft(**fields)


def save(conn, draft=None, message_ts="1700000000.000100", already_done_ids=()) -> int:
    return create_task(
        conn,
        channel_id="C1",
        message_ts=message_ts,
        draft=draft or make_draft(),
        created_by="UADMIN",
        already_done_ids=already_done_ids,
        now=NOW,
    )


def targets_by_user(conn, task_id):
    rows = conn.execute("SELECT * FROM task_targets WHERE task_id = ?", (task_id,)).fetchall()
    return {row["slack_user_id"]: row for row in rows}


def test_connect_sets_pragmas(tmp_path):
    connection = connect(tmp_path / "p.db")
    try:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    finally:
        connection.close()


def test_migrate_creates_tables_and_is_idempotent(tmp_path):
    connection = connect(tmp_path / "m.db")
    try:
        assert migrate(connection) == ["001_initial.sql"]
        tables = {
            row["name"]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {"tasks", "task_targets", "reminder_log", "schema_migrations"} <= tables
        assert migrate(connection) == []
    finally:
        connection.close()


def test_create_task_writes_task_and_targets(conn):
    draft = make_draft(completion_rule=CompletionRule.only("white_check_mark"))
    task_id = save(conn, draft=draft)

    task = get_task_by_message(conn, "C1", "1700000000.000100")
    assert task["id"] == task_id
    assert task["description"] == "Sign the waiver"
    assert task["completion_rule"] == "emoji"
    assert task["completion_emoji"] == "white_check_mark"
    assert task["template"] == "waiver"
    assert task["status"] == "active"
    assert task["created_by"] == "UADMIN"
    assert from_iso_utc(task["created_at"]) == NOW

    targets = targets_by_user(conn, task_id)
    assert set(targets) == {"U1", "U2", "U3"}
    for row in targets.values():
        assert row["status"] == "pending"
        assert row["done_at"] is None
        assert row["done_via"] is None
        assert row["reminders_sent"] == 0
        assert row["next_reminder_at"] is None


def test_any_rule_stores_null_emoji(conn):
    task_id = save(conn)
    task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    assert task["completion_rule"] == "any"
    assert task["completion_emoji"] is None


def test_already_reacted_users_are_done(conn):
    task_id = save(conn, already_done_ids=["U2", "USOMEONE_ELSE"])
    targets = targets_by_user(conn, task_id)

    assert targets["U2"]["status"] == "done"
    assert targets["U2"]["done_via"] == "reaction"
    assert from_iso_utc(targets["U2"]["done_at"]) == NOW
    assert targets["U1"]["status"] == "pending"
    # People who reacted but aren't targets don't get a row.
    assert "USOMEONE_ELSE" not in targets


def test_all_targets_already_done_still_creates_active_task(conn):
    task_id = save(conn, already_done_ids=["U1", "U2", "U3"])
    task = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
    assert task["status"] == "active"
    assert target_counts(conn, task_id) == (3, 3)


def test_deadline_none_is_stored_as_null(conn):
    task_id = save(conn)
    row = conn.execute("SELECT deadline_utc FROM tasks WHERE id = ?", (task_id,)).fetchone()
    assert row["deadline_utc"] is None


def test_deadline_round_trips(conn):
    deadline = datetime(2026, 1, 9, 4, 59, tzinfo=UTC)
    task_id = save(conn, draft=make_draft(deadline_utc=deadline))
    row = conn.execute("SELECT deadline_utc FROM tasks WHERE id = ?", (task_id,)).fetchone()
    assert row["deadline_utc"] == "2026-01-09T04:59:00Z"
    assert from_iso_utc(row["deadline_utc"]) == deadline


def test_duplicate_message_raises_and_leaves_one_task(conn):
    first_id = save(conn)
    with pytest.raises(sqlite3.IntegrityError):
        save(conn, draft=make_draft(target_user_ids=("U9",)))

    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    # The failed call's targets were rolled back too.
    assert set(targets_by_user(conn, first_id)) == {"U1", "U2", "U3"}
    assert conn.execute("SELECT COUNT(*) FROM task_targets").fetchone()[0] == 3


def test_foreign_keys_are_enforced(conn):
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute(
                "INSERT INTO task_targets (task_id, slack_user_id) VALUES (?, ?)", (999, "U1")
            )


def test_check_constraint_rejects_bad_status(conn):
    task_id = save(conn)
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute("UPDATE tasks SET status = 'bogus' WHERE id = ?", (task_id,))
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute("UPDATE task_targets SET status = 'bogus' WHERE task_id = ?", (task_id,))


def test_check_constraint_requires_emoji_for_emoji_rule(conn):
    task_id = save(conn)
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute("UPDATE tasks SET completion_rule = 'emoji' WHERE id = ?", (task_id,))


def test_target_counts(conn):
    task_id = save(conn, already_done_ids=["U1"])
    assert target_counts(conn, task_id) == (1, 3)


def test_target_counts_for_task_without_targets(conn):
    assert target_counts(conn, 12345) == (0, 0)


def test_get_task_by_message_returns_none_for_unknown(conn):
    save(conn)
    assert get_task_by_message(conn, "C1", "9999999999.000000") is None
    assert get_task_by_message(conn, "C_OTHER", "1700000000.000100") is None
