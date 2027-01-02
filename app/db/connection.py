"""Open SQLite connections and apply schema migrations.

Usage: open one short-lived connection per unit of work (one Slack event, one
scheduler tick), use it, then close it. Never share a connection between threads;
each thread opens its own.

    conn = connect(config.db_path)
    try:
        ...
    finally:
        conn.close()
"""

import sqlite3
from pathlib import Path

from app.timeutils import to_iso_utc, utc_now

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    # Rows behave like tuples but can also be read by column name: row["status"].
    conn.row_factory = sqlite3.Row
    # Foreign keys are OFF by default in SQLite, and the setting is per connection,
    # so every new connection has to turn it on.
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL mode lets the future reminder worker thread and the Bolt handler threads
    # read and write at the same time without blocking each other.
    conn.execute("PRAGMA journal_mode = WAL")
    # If another connection holds the write lock, wait up to 5 seconds instead of
    # failing immediately with "database is locked".
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Apply any .sql files in migrations/ that haven't been applied yet.

    Files run in filename order (001_..., 002_..., ...). Returns the filenames
    applied by this call, so a second call returns [].
    """
    with conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " filename TEXT PRIMARY KEY,"
            " applied_at TEXT NOT NULL)"
        )

    already_applied = {
        row["filename"] for row in conn.execute("SELECT filename FROM schema_migrations")
    }

    applied_now = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name in already_applied:
            continue
        # Note: executescript() first COMMITs any open transaction, then runs the
        # script's statements one by one. So a migration and its schema_migrations
        # row are saved in two steps; if the script fails halfway, fix the file and
        # the database by hand before running again.
        conn.executescript(path.read_text(encoding="utf-8"))
        with conn:
            conn.execute(
                "INSERT INTO schema_migrations (filename, applied_at) VALUES (?, ?)",
                (path.name, to_iso_utc(utc_now())),
            )
        applied_now.append(path.name)
    return applied_now
