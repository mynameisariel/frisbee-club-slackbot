from datetime import UTC, datetime

import pytest

from app.models import CompletionRule, TaskDraft
from app.timeutils import from_iso_utc, to_iso_utc


def make_draft(**overrides):
    fields = {
        "description": "Sign the waiver",
        "deadline_utc": None,
        "target_user_ids": ("U1",),
        "completion_rule": CompletionRule.only("white_check_mark"),
        "template": "waiver",
    }
    return TaskDraft(**{**fields, **overrides})


def test_emoji_rule_ignores_skin_tone():
    rule = CompletionRule.only("+1")
    assert rule.matches("+1")
    assert rule.matches("+1::skin-tone-4")
    assert not rule.matches("-1")


def test_any_rule_matches_everything():
    assert CompletionRule.any_reaction().matches("tada")


@pytest.mark.parametrize(
    ("kind", "emoji"), [("emoji", None), ("emoji", ""), ("any", "tada"), ("some", None)]
)
def test_inconsistent_rules_rejected(kind, emoji):
    with pytest.raises(ValueError):
        CompletionRule(kind, emoji)


def test_draft_rejects_naive_deadline():
    with pytest.raises(ValueError, match="timezone-aware"):
        make_draft(deadline_utc=datetime(2027, 1, 9, 23, 59))


def test_draft_rejects_unknown_template():
    with pytest.raises(ValueError, match="template"):
        make_draft(template="jersey")


def test_iso_round_trip():
    dt = datetime(2027, 1, 9, 4, 59, tzinfo=UTC)
    assert to_iso_utc(dt) == "2027-01-09T04:59:00Z"
    assert from_iso_utc("2027-01-09T04:59:00Z") == dt


def test_iso_refuses_naive():
    with pytest.raises(ValueError):
        to_iso_utc(datetime(2027, 1, 9))
