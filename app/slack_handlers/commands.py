"""Slash command handlers.

Handlers are plain functions so tests can call them with fake `ack`/`respond`.
`register` wires them to the Bolt app; Bolt passes arguments by parameter name.
"""

import logging

from slack_bolt import App

logger = logging.getLogger(__name__)


def handle_ping(ack, respond, command):
    ack()  # acknowledgement within 3seconds
    logger.info("/ping from user=%s", command["user_id"])
    respond("pong :flying_disc:")


def handle_remind_me(ack, respond, command):
    ack()
    logger.info("/remind-me reminder request from user=%s", command["user_id"])
    respond("reminding you about this event!")


def register(app: App) -> None:
    app.command("/ping")(handle_ping)
    app.command("/remind-me")(handle_remind_me)
