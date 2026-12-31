"""Slack entry points: shortcuts, modals, events and slash commands."""

from slack_bolt import App

from app.slack_handlers import commands


def register_all(app: App) -> None:
    commands.register(app)
