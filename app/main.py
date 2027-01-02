"""Start the bot: load config, build the Bolt app, connect over Socket Mode.

Run from the project root with:  python -m app.main
"""

import logging
import os
import sys

from dotenv import load_dotenv
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from app.config import Config, ConfigError, load_config
from app.db.connection import connect, migrate
from app.providers import get_provider
from app.providers.base import DraftProvider
from app.slack_handlers import register_all

logger = logging.getLogger("frisbee_bot")


def configure_logging(level: str) -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # The Slack libraries log request/response payloads at DEBUG, which can include
    # message text. Keep them quiet so user content never reaches our logs.
    logging.getLogger("slack_bolt").setLevel(logging.WARNING)
    logging.getLogger("slack_sdk").setLevel(logging.WARNING)


def build_app(config: Config, provider: DraftProvider) -> App:
    # App() calls auth.test with the bot token, so a bad token fails here, at startup.
    app = App(token=config.slack_bot_token)
    register_all(app, config, provider)
    return app


def prepare_database(config: Config) -> None:
    """Create or upgrade the SQLite schema before any handler can touch it."""
    conn = connect(config.db_path)
    try:
        applied = migrate(conn)
    finally:
        conn.close()
    if applied:
        logger.info("Applied migrations: %s", ", ".join(applied))


def main() -> int:
    load_dotenv()
    try:
        config = load_config(os.environ)
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 1

    configure_logging(config.log_level)
    if not config.admin_user_ids:
        logger.warning("ADMIN_USER_IDS is empty: nobody can run admin actions")

    prepare_database(config)
    provider = get_provider(config)
    app = build_app(config, provider)
    logger.info("Connecting to Slack over Socket Mode")
    SocketModeHandler(app, config.slack_app_token).start()  # blocks until Ctrl+C
    return 0


if __name__ == "__main__":
    sys.exit(main())
