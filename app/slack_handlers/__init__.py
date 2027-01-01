"""Slack entry points: shortcuts, modals, events and slash commands."""

from slack_bolt import App

from app.slack_handlers import commands, scratch  # TODO: remove scratch after Step 0


def register_all(app: App) -> None:
    commands.register(app)
    scratch.register(app)  # TODO: remove after Step 0
