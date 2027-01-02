from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.config import load_config
from app.models import DEFAULT_EMOJI, CompletionRule, SourceMessage
from app.providers import get_provider
from app.providers.heuristic import (
    HeuristicProvider,
    Mentions,
    clean_description,
    extract_mentions,
    find_completion_rule,
    find_deadline,
    guess_template,
    resolve_targets,
)

TORONTO = ZoneInfo("America/Toronto")
# A fixed "now" so date tests never depend on the real clock: Wednesday noon.
NOW = datetime(2027, 1, 6, 12, 0, tzinfo=TORONTO)


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


class FakeDirectory:
    def __init__(self, channels=None, groups=None, bots=(), failing_groups=()):
        self.channels = channels or {}
        self.groups = groups or {}
        self.bots = set(bots)
        self.failing_groups = set(failing_groups)

    def channel_member_ids(self, channel_id):
        return list(self.channels.get(channel_id, []))

    def usergroup_member_ids(self, group_id):
        if group_id in self.failing_groups:
            raise LookupError("paid_teams_only")
        return list(self.groups[group_id])

    def is_human(self, user_id):
        return user_id not in self.bots


def message(text, author_id="UADMIN", channel_id="C1"):
    return SourceMessage(channel_id=channel_id, ts="1.0", text=text, author_id=author_id)


# --- clean_description ----------------------------------------------------------------


def test_clean_description_strips_and_caps():
    assert clean_description("  hello \n") == "hello"
    assert len(clean_description("x" * 5000)) == 3000


def test_clean_description_decodes_slack_escapes():
    assert clean_description("Pay &amp; sign &lt;3") == "Pay & sign <3"
    assert clean_description("literal &amp;lt;") == "literal &lt;"


# --- extract_mentions -----------------------------------------------------------------


def test_extract_user_mentions_with_and_without_labels():
    mentions = extract_mentions("hi <@U1|bob> and <@W2ABC> and <@U1> again")
    assert mentions == Mentions(user_ids=("U1", "W2ABC"), group_ids=(), broadcast=False)


def test_extract_group_mentions():
    mentions = extract_mentions("<!subteam^S1|@board> <!subteam^S2> <!subteam^S1>")
    assert mentions.group_ids == ("S1", "S2")
    assert mentions.user_ids == ()


@pytest.mark.parametrize("text", ["<!here>", "<!channel>", "<!everyone>", "<!here|here> hi"])
def test_extract_broadcast(text):
    assert extract_mentions(text).broadcast


def test_channel_link_is_not_a_mention():
    assert extract_mentions("see <#C123|general>") == Mentions()


# --- resolve_targets ------------------------------------------------------------------


def test_mentions_and_groups_exclude_bots_and_author():
    directory = FakeDirectory(groups={"S1": ["U2", "U3", "UBOT", "UADMIN"]}, bots={"UBOT"})
    mentions = extract_mentions("<@U1> <@U2> <!subteam^S1|@board>")

    targets, notes = resolve_targets(mentions, message("x"), directory)

    assert targets == ("U1", "U2", "U3")
    assert notes == ["Targets: 2 mentions + 1 group (3 people)"]


def test_no_mentions_uses_all_channel_members():
    directory = FakeDirectory(channels={"C1": ["U1", "UBOT", "UADMIN", "U2"]}, bots={"UBOT"})

    targets, notes = resolve_targets(Mentions(), message("x"), directory)

    assert targets == ("U1", "U2")
    assert notes == ["Targets: all channel members (2 people)"]


def test_broadcast_is_union_of_mentions_and_channel():
    directory = FakeDirectory(channels={"C1": ["U2", "U3"]})
    mentions = extract_mentions("<!here> <@U9> <@U2>")

    targets, notes = resolve_targets(mentions, message("x"), directory)

    assert targets == ("U9", "U2", "U3")
    assert notes == ["Targets: all channel members + 2 mentions (3 people)"]


def test_failed_group_adds_note_and_continues():
    directory = FakeDirectory(failing_groups={"S1"}, channels={"C1": ["U5"]})
    mentions = extract_mentions("<!subteam^S1|@board> <@U1>")

    targets, notes = resolve_targets(mentions, message("x"), directory)

    # A group was mentioned, so we don't fall back to the whole channel.
    assert targets == ("U1",)
    assert notes[0].startswith("Couldn't expand a user group")
    assert notes[1] == "Targets: 1 mention (1 person)"


def test_message_without_author_keeps_everyone():
    directory = FakeDirectory(channels={"C1": ["U1"]})
    targets, _ = resolve_targets(Mentions(), message("x", author_id=None), directory)
    assert targets == ("U1",)


# --- find_deadline --------------------------------------------------------------------

# Expected values are in UTC. Toronto is UTC-5 in winter (EST), UTC-4 in summer (EDT).
ANNOUNCEMENTS = [
    # No time given -> 23:59 local on that day.
    ("Waivers due by Friday, react ✅ when signed <@U123>", utc(2027, 1, 9, 4, 59)),
    (
        "<!channel> pay $40 e-transfer to treasurer@example.com before next Sunday 6pm",
        utc(2027, 1, 10, 23, 0),
    ),
    ("League fees are due January 15", utc(2027, 1, 16, 4, 59)),
    ("Sign the waiver now please", None),
    # An event time, not really a deadline, but the admin can fix it in the modal.
    ("Practice Sunday 10am, no need to react", utc(2027, 1, 10, 15, 0)),
    ("Hey team, please sign your waiver on the club website", None),
    ("Due by Fri Jan 8 at noon", utc(2027, 1, 8, 17, 0)),
    # "$40" is not the year 2040; "Sun" and "may" here are ordinary words.
    ("Dues are $40, pay before Jan 20. Sun is out, may be fun", utc(2027, 1, 21, 4, 59)),
    # The trigger-word candidate wins over the earlier "on Tuesday".
    (
        "We had 14 people out on Tuesday! Reminder: waivers due by Jan 12",
        utc(2027, 1, 13, 4, 59),
    ),
    ("Sign waivers before Monday midnight", utc(2027, 1, 12, 4, 59)),
    ("Please sign by midnight", utc(2027, 1, 7, 4, 59)),
    ("Registration closes tomorrow", utc(2027, 1, 8, 4, 59)),
    ("Fees are 40 dollars, due on the 20th", utc(2027, 1, 21, 4, 59)),
    ("Deadline: 2027-01-12 19:00", utc(2027, 1, 13, 0, 0)),
    ("Jerseys 10% off, we won 2-1 on the weekend :tada:", None),
    ("Waivers were due Jan 5", utc(2028, 1, 6, 4, 59)),  # see note below
]


@pytest.mark.parametrize(("text", "expected"), ANNOUNCEMENTS)
def test_deadline_in_realistic_announcements(text, expected):
    deadline, phrase = find_deadline(text, NOW, TORONTO)
    assert deadline == expected
    assert (phrase is None) == (expected is None)


# Known limitation: with PREFER_DATES_FROM="future", a date that already passed this
# year ("Jan 5" when it's Jan 6) rolls over to next year instead of being dropped.


def test_deadline_is_timezone_aware_utc():
    deadline, phrase = find_deadline("due by Friday", NOW, TORONTO)
    assert deadline.tzinfo == UTC
    assert phrase == "by Friday"


def test_deadline_across_spring_forward_uses_daylight_time():
    # Clocks go forward on 2027-03-14, so 7pm that evening is EDT (UTC-4), not EST.
    deadline, _ = find_deadline("Pay by March 14 at 7pm", NOW, TORONTO)
    assert deadline == utc(2027, 3, 14, 23, 0)


def test_default_end_of_day_across_fall_back_uses_standard_time():
    # Clocks go back on 2027-11-07 at 2am, so 23:59 that night is EST (UTC-5).
    deadline, _ = find_deadline("Sign by Nov 7", NOW, TORONTO)
    assert deadline == utc(2027, 11, 8, 4, 59)


def test_today_only_counts_after_a_trigger_word():
    assert find_deadline("due by today", NOW, TORONTO)[0] == utc(2027, 1, 7, 4, 59)
    assert find_deadline("Great practice today everyone", NOW, TORONTO) == (None, None)


def test_ambiguous_words_are_not_dates():
    assert find_deadline("The sun is out, we may play. I sat out", NOW, TORONTO) == (None, None)


def test_slack_markup_is_ignored():
    text = "<@U1> sign at <https://example.com/form-2027-01-09|the form> :+1: by Jan 15"
    deadline, phrase = find_deadline(text, NOW, TORONTO)
    assert deadline == utc(2027, 1, 16, 4, 59)
    assert phrase == "by Jan 15"


def test_absurdly_far_dates_are_dropped():
    assert find_deadline("due Dec 31 9999", NOW, TORONTO) == (None, None)


def test_past_time_today_is_dropped():
    assert find_deadline("due at 9am", NOW, TORONTO) == (None, None)


@pytest.mark.parametrize("text", ["", "   ", "✅✅✅", "a" * 5000, "32/13/2027", "\x00"])
def test_weird_input_gives_no_deadline(text):
    assert find_deadline(text, NOW, TORONTO) == (None, None)


# Known misparse (dateparser): "Tryouts on the 10th at 6pm" becomes October 6 at 6pm,
# because "10th" is read as the month. Not asserted; an admin reviews every draft.


# --- find_completion_rule -------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("react ✅ when signed", CompletionRule.only("white_check_mark")),
        ("please react with :heavy_check_mark: once paid", CompletionRule.only("heavy_check_mark")),
        ("React with ✔️ when done", CompletionRule.only("heavy_check_mark")),
        ("reacting 👍 is enough", CompletionRule.only("+1")),
        ("react :+1::skin-tone-2: when signed", CompletionRule.only("+1")),
        ("React with any emoji when done", CompletionRule.any_reaction()),
        ("Leave any reaction once signed", CompletionRule.any_reaction()),
        # An emoji far from any "react" word is decoration, so we use the default.
        (":tada: Waivers are open! Sign them soon please", CompletionRule.only(DEFAULT_EMOJI)),
        ("Sign the waiver", CompletionRule.only(DEFAULT_EMOJI)),
    ],
)
def test_completion_rule(text, expected):
    assert find_completion_rule(text) == expected


def test_emoji_far_after_react_is_ignored():
    text = "react when done. " + "x" * 50 + " :tada:"
    assert find_completion_rule(text) == CompletionRule.only(DEFAULT_EMOJI)


# --- guess_template -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Pay $40 by Friday", "payment"),
        ("League FEES due", "payment"),
        ("Send an e-transfer to the treasurer", "payment"),
        ("Interac etransfer please", "payment"),
        ("React once you've paid", "payment"),
        ("Club dues are due", "payment"),
        ("Sign the waiver", "waiver"),
        ("Check the display on the website", "waiver"),
    ],
)
def test_guess_template(text, expected):
    assert guess_template(text) == expected


# --- HeuristicProvider ----------------------------------------------------------------


def test_provider_builds_a_full_draft():
    directory = FakeDirectory(channels={"C1": ["U1", "U2", "UBOT", "UADMIN"]}, bots={"UBOT"})
    text = "  <!channel> League fees are due January 15, react :moneybag: once paid  "

    draft = HeuristicProvider(TORONTO).draft(message(text), directory, NOW)

    assert draft.description == text.strip()
    assert draft.deadline_utc == utc(2027, 1, 16, 4, 59)
    assert draft.target_user_ids == ("U1", "U2")
    assert draft.completion_rule == CompletionRule.only("moneybag")
    assert draft.template == "payment"
    assert draft.notes == (
        "Targets: all channel members (2 people)",
        "Deadline from 'January 15'",
    )


def test_provider_notes_missing_deadline():
    directory = FakeDirectory(channels={"C1": ["U1"]})
    draft = HeuristicProvider(TORONTO).draft(message("Sign the waiver"), directory, NOW)
    assert draft.deadline_utc is None
    assert draft.notes[-1] == "No deadline found"


def test_get_provider_uses_club_timezone():
    config = load_config(
        {"SLACK_BOT_TOKEN": "xoxb-t", "SLACK_APP_TOKEN": "xapp-t", "CLUB_TIMEZONE": "Asia/Tokyo"}
    )
    provider = get_provider(config)
    assert isinstance(provider, HeuristicProvider)
    assert provider.tz == ZoneInfo("Asia/Tokyo")
