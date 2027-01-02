-- 001_initial.sql: the first version of the schema.
--
-- Every time column (*_at, *_utc) holds ISO-8601 UTC text like 2026-01-09T04:59:00Z,
-- written and read with app/timeutils.py (to_iso_utc / from_iso_utc).
-- The schema_migrations table is created by migrate() in connection.py, not here.

-- One row per tracked Slack message.
CREATE TABLE tasks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id       TEXT NOT NULL,
    message_ts       TEXT NOT NULL,
    description      TEXT NOT NULL,
    deadline_utc     TEXT NULL,
    completion_rule  TEXT NOT NULL CHECK (completion_rule IN ('any', 'emoji')),
    completion_emoji TEXT NULL,
    template         TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'closed')),
    created_by       TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    -- A Slack message can only be tracked once.
    UNIQUE (channel_id, message_ts),
    -- An 'emoji' rule must name its emoji; an 'any' rule must not.
    CHECK (
        (completion_rule = 'emoji' AND completion_emoji IS NOT NULL)
        OR (completion_rule = 'any' AND completion_emoji IS NULL)
    )
);

-- One row per person who has to do a task.
CREATE TABLE task_targets (
    task_id          INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    slack_user_id    TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'done', 'unreachable')),
    done_at          TEXT NULL,
    done_via         TEXT NULL
                     CHECK (done_via IS NULL OR done_via IN ('reaction', 'admin', 'sheet')),
    reminders_sent   INTEGER NOT NULL DEFAULT 0,
    last_reminder_at TEXT NULL,
    -- Stays NULL until the reminder scheduler (M4) fills it in.
    next_reminder_at TEXT NULL,
    PRIMARY KEY (task_id, slack_user_id)
);

-- The scheduler will ask "which pending targets are due for a reminder?".
CREATE INDEX idx_task_targets_due ON task_targets (status, next_reminder_at);

-- A history of every reminder DM we sent.
CREATE TABLE reminder_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id       INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    slack_user_id TEXT NOT NULL,
    sent_at       TEXT NOT NULL,
    level         INTEGER NOT NULL,
    slack_ts      TEXT NULL
);
