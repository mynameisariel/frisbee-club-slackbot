"""Draft providers: turn a Slack message into a TaskDraft (M2)."""

from app.config import Config
from app.providers.base import DraftProvider
from app.providers.heuristic import HeuristicProvider


def get_provider(config: Config) -> DraftProvider:
    # A future LLM_ENABLED setting would be checked here to pick an LLM provider instead.
    return HeuristicProvider(config.club_timezone)
