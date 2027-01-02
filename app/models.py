"""Shared data types. Everything downstream of a provider consumes a TaskDraft."""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

TEMPLATES = ("waiver", "payment")
DEFAULT_EMOJI = "white_check_mark"

# allow reactions of different skin tones to count
_SKIN_TONE = re.compile(r"::skin-tone-\d$")


@dataclass(frozen=True)
class SourceMessage:
    """The Slack message being tracked, in our own shape (not Slack's payload)."""

    channel_id: str
    ts: str
    text: str
    author_id: str | None  # None for messages posted by integrations without a user


@dataclass(frozen=True)
class CompletionRule:
    kind: Literal["any", "emoji"]
    emoji: str | None = None  # emoji name without colons, e.g. "white_check_mark"

    def __post_init__(self):
        if self.kind not in ("any", "emoji"):
            raise ValueError(f"unknown completion rule kind: {self.kind!r}")
        if (self.kind == "emoji") != bool(self.emoji):
            raise ValueError("an emoji rule needs an emoji name; an 'any' rule must not have one")

    @classmethod
    def any_reaction(cls) -> "CompletionRule":
        return cls("any")

    @classmethod
    def only(cls, emoji: str) -> "CompletionRule":
        return cls("emoji", emoji)

    def matches(self, reaction_name: str) -> bool:
        if self.kind == "any":
            return True
        return _SKIN_TONE.sub("", reaction_name) == self.emoji


@dataclass(frozen=True)
class TaskDraft:
    description: str
    deadline_utc: datetime | None  # timezone-aware, UTC
    target_user_ids: tuple[str, ...]
    completion_rule: CompletionRule
    template: str
    # Human-readable findings from the provider, shown as the modal's summary line.
    notes: tuple[str, ...] = ()

    def __post_init__(self):
        if self.deadline_utc is not None and self.deadline_utc.utcoffset() is None:
            raise ValueError("deadline_utc must be timezone-aware")
        if self.template not in TEMPLATES:
            raise ValueError(f"unknown template: {self.template!r}")
