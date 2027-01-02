"""Interfaces for draft providers.

A provider turns a SourceMessage into a TaskDraft. It may ask a Directory about
people, but never calls Slack directly, so it can be tested with a fake Directory.
A future LLMProvider implements the same DraftProvider protocol.
"""

from datetime import datetime
from typing import Protocol

from app.models import SourceMessage, TaskDraft


class Directory(Protocol):
    def channel_member_ids(self, channel_id: str) -> list[str]:
        """All member user IDs of a channel."""
        ...

    def usergroup_member_ids(self, group_id: str) -> list[str]:
        """Members of a user group. Raises LookupError if Slack refuses (e.g. free plan)."""
        ...

    def is_human(self, user_id: str) -> bool:
        """False for bots, deactivated users, Slackbot and this bot itself."""
        ...


class DraftProvider(Protocol):
    def draft(self, message: SourceMessage, directory: Directory, now: datetime) -> TaskDraft:
        """Build a prefilled draft. `now` is timezone-aware."""
        ...
