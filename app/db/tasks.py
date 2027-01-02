"""Query functions for the tasks and task_targets tables.

Each function takes an open connection as its first argument (see connection.py).
"""

import sqlite3
from collections.abc import Iterable
from datetime import datetime

from app.models import TaskDraft
from app.timeutils import to_iso_utc


def create_task(
    conn: sqlite3.Connection,
    *,
    channel_id: str,
    message_ts: str,
    draft: TaskDraft,
    created_by: str,
    already_done_ids: Iterable[str],
    now: datetime,
) -> int:
    """Save a new task and one target row per person. Returns the new task id.

    Users in already_done_ids (people who reacted before tracking started) are
    saved as done right away. Raises sqlite3.IntegrityError if this message is
    already tracked.
    """
    already_done = set(already_done_ids)
    now_text = to_iso_utc(now)
    if draft.deadline_utc is None:
        deadline_text = None
    else:
        deadline_text = to_iso_utc(draft.deadline_utc)

    # `with conn:` wraps everything in one transaction: it commits if the block
    # finishes, and rolls back if anything raises (for example a duplicate
    # message), so we never leave a task without its targets.
    with conn:
        cursor = conn.execute(
            "INSERT INTO tasks ("
            " channel_id, message_ts, description, deadline_utc,"
            " completion_rule, completion_emoji, template, status, created_by, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            (
                channel_id,
                message_ts,
                draft.description,
                deadline_text,
                draft.completion_rule.kind,
                draft.completion_rule.emoji,
                draft.template,
                created_by,
                now_text,
            ),
        )
        task_id = cursor.lastrowid

        for user_id in draft.target_user_ids:
            if user_id in already_done:
                conn.execute(
                    "INSERT INTO task_targets (task_id, slack_user_id, status, done_at, done_via)"
                    " VALUES (?, ?, 'done', ?, 'reaction')",
                    (task_id, user_id, now_text),
                )
            else:
                conn.execute(
                    "INSERT INTO task_targets (task_id, slack_user_id, status)"
                    " VALUES (?, ?, 'pending')",
                    (task_id, user_id),
                )

    # Even if every target is already done we keep the task 'active' here.
    # Closing finished tasks is handled separately (M3).
    return task_id


def get_task_by_message(
    conn: sqlite3.Connection, channel_id: str, message_ts: str
) -> sqlite3.Row | None:
    """Return the task tracking this Slack message, or None if it isn't tracked."""
    return conn.execute(
        "SELECT * FROM tasks WHERE channel_id = ? AND message_ts = ?",
        (channel_id, message_ts),
    ).fetchone()


def target_counts(conn: sqlite3.Connection, task_id: int) -> tuple[int, int]:
    """Return (done, total) for a task's targets."""
    row = conn.execute(
        "SELECT"
        " COUNT(*) AS total,"
        " SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END) AS done"
        " FROM task_targets WHERE task_id = ?",
        (task_id,),
    ).fetchone()
    # SUM() of zero rows is NULL in SQL, so fall back to 0.
    return (row["done"] or 0, row["total"])
