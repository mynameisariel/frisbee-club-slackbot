"""Slack entry points: shortcuts, modals, events and slash commands."""

from slack_bolt import App

from app.config import Config
from app.providers.base import DraftProvider
from app.slack_handlers import commands, track_message

# scratch.py is kept for reference; register it temporarily in place of track_message to
# experiment (both use the same shortcut/callback IDs, so never register both).


def register_all(app: App, config: Config, provider: DraftProvider) -> None:
    commands.register(app)
    track_message.register(app, config, provider)
