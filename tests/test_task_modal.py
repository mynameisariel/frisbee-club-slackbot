from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.models import CompletionRule, TaskDraft
from app.slack_handlers import task_modal as tm

TZ = ZoneInfo("America/Toronto")
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
METADATA = tm.encode_metadata("C1", "1700000000.000100", "UAUTHOR")

# Which key each element type uses in view["state"]["values"], and where its prefill lives.
_STATE_KEYS = {
    "plain_text_input": ("value", "initial_value"),
    "multi_users_select": ("selected_users", "initial_users"),
    "datepicker": ("selected_date", "initial_date"),
    "timepicker": ("selected_time", "initial_time"),
    "radio_buttons": ("selected_option", "initial_option"),
    "static_select": ("selected_option", "initial_option"),
}


def unedited_state(view: dict) -> dict:
    """The state_values Slack would send if the admin submitted without changing anything."""
    values = {}
    for block in view["blocks"]:
        if block["type"] != "input":
            continue
        element = block["element"]
        state_key, initial_key = _STATE_KEYS[element["type"]]
        default = [] if state_key == "selected_users" else None
        values[block["block_id"]] = {
            element["action_id"]: {
                "type": element["type"],
                state_key: element.get(initial_key, default),
            }
        }
    return values


def set_value(state: dict, block_id: str, key: str, value) -> dict:
    (action,) = state[block_id].values()
    action[key] = value
    return state


def make_draft(**overrides) -> TaskDraft:
    fields = dict(
        description="Sign the waiver",
        deadline_utc=datetime(2027, 1, 10, 4, 59, tzinfo=UTC),  # 23:59 Toronto on Jan 9
        target_user_ids=("U1", "U2"),
        completion_rule=CompletionRule.only("white_check_mark"),
        template="waiver",
        notes=("Found 2 people", "Deadline from text"),
    )
    fields.update(overrides)
    return TaskDraft(**fields)


def block(view: dict, block_id: str) -> dict:
    return next(b for b in view["blocks"] if b.get("block_id") == block_id)


def round_trip(draft: TaskDraft):
    view = tm.build_task_view(draft, METADATA, TZ)
    return tm.parse_submission(unedited_state(view), TZ, NOW)


# --- round trips --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "draft",
    [
        make_draft(),
        make_draft(deadline_utc=None),
        make_draft(completion_rule=CompletionRule.any_reaction(), template="payment"),
    ],
    ids=["with_deadline", "without_deadline", "any_reaction"],
)
def test_round_trip(draft):
    parsed, errors = round_trip(draft)
    assert errors == {}
    assert parsed == TaskDraft(
        description=draft.description,
        deadline_utc=draft.deadline_utc,
        target_user_ids=draft.target_user_ids,
        completion_rule=draft.completion_rule,
        template=draft.template,
        notes=(),
    )


# --- view structure -----------------------------------------------------------------------


def test_task_view_shape():
    view = tm.build_task_view(make_draft(), METADATA, TZ)
    assert view["type"] == "modal"
    assert view["callback_id"] == tm.CALLBACK_ID == "track_task_submit"
    assert len(view["title"]["text"]) <= 24
    assert view["submit"]["text"] == "Start tracking"
    assert view["close"]["text"] == "Cancel"
    assert view["private_metadata"] == METADATA
    assert view["blocks"][0] == {
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": "Found 2 people · Deadline from text"}],
    }
    time_element = block(view, tm.DEADLINE_TIME_BLOCK)["element"]
    assert time_element["timezone"] == "America/Toronto"
    assert time_element["initial_time"] == "23:59"
    assert block(view, tm.DEADLINE_DATE_BLOCK)["element"]["initial_date"] == "2027-01-09"
    assert "e.g. white_check_mark" in block(view, tm.COMPLETION_EMOJI_BLOCK)["hint"]["text"]


def test_initial_options_are_one_of_the_options():
    view = tm.build_task_view(make_draft(template="payment"), METADATA, TZ)
    for block_id in (tm.COMPLETION_KIND_BLOCK, tm.TEMPLATE_BLOCK):
        element = block(view, block_id)["element"]
        assert element["initial_option"] in element["options"]
    labels = [o["text"]["text"] for o in block(view, tm.TEMPLATE_BLOCK)["element"]["options"]]
    assert labels == ["Waiver", "Payment"]


def test_empty_initial_values_are_omitted():
    draft = make_draft(
        description="",
        deadline_utc=None,
        target_user_ids=(),
        completion_rule=CompletionRule.any_reaction(),
        notes=(),
    )
    view = tm.build_task_view(draft, METADATA, TZ)

    assert all(b["type"] != "context" for b in view["blocks"])
    assert "initial_value" not in block(view, tm.DESCRIPTION_BLOCK)["element"]
    assert "initial_users" not in block(view, tm.TARGETS_BLOCK)["element"]
    assert "initial_date" not in block(view, tm.DEADLINE_DATE_BLOCK)["element"]
    assert "initial_time" not in block(view, tm.DEADLINE_TIME_BLOCK)["element"]
    assert "initial_value" not in block(view, tm.COMPLETION_EMOJI_BLOCK)["element"]
    # Nothing anywhere in the view is None or an empty string.
    text = str(view)
    assert "None" not in text and "''" not in text


@pytest.mark.parametrize("view", [tm.build_loading_view(), tm.build_error_view("Oops")])
def test_message_views_have_no_submit(view):
    assert view["type"] == "modal"
    assert "submit" not in view
    assert view["close"]["type"] == "plain_text"
    assert len(view["title"]["text"]) <= 24
    assert view["blocks"][0]["type"] == "section"


def test_loading_and_error_text():
    assert tm.build_loading_view()["blocks"][0]["text"]["text"] == "Preparing task…"
    assert tm.build_error_view("Could not read message")["blocks"][0]["text"]["text"] == (
        "Could not read message"
    )


def test_metadata_round_trip():
    assert tm.decode_metadata(METADATA) == {
        "channel_id": "C1",
        "message_ts": "1700000000.000100",
        "author_id": "UAUTHOR",
    }
    assert tm.decode_metadata(tm.encode_metadata("C1", "1.2", None))["author_id"] is None


# --- validation ---------------------------------------------------------------------------


def base_state() -> dict:
    return unedited_state(tm.build_task_view(make_draft(), METADATA, TZ))


def test_blank_description():
    state = set_value(base_state(), tm.DESCRIPTION_BLOCK, "value", "   ")
    draft, errors = tm.parse_submission(state, TZ, NOW)
    assert draft is None
    assert set(errors) == {tm.DESCRIPTION_BLOCK}


def test_missing_description_value_none():
    state = set_value(base_state(), tm.DESCRIPTION_BLOCK, "value", None)
    assert set(tm.parse_submission(state, TZ, NOW)[1]) == {tm.DESCRIPTION_BLOCK}


def test_no_targets():
    state = set_value(base_state(), tm.TARGETS_BLOCK, "selected_users", [])
    assert set(tm.parse_submission(state, TZ, NOW)[1]) == {tm.TARGETS_BLOCK}


def test_time_without_date():
    state = set_value(base_state(), tm.DEADLINE_DATE_BLOCK, "selected_date", None)
    assert set(tm.parse_submission(state, TZ, NOW)[1]) == {tm.DEADLINE_TIME_BLOCK}


def test_deadline_in_past():
    state = set_value(base_state(), tm.DEADLINE_DATE_BLOCK, "selected_date", "2026-12-31")
    assert set(tm.parse_submission(state, TZ, NOW)[1]) == {tm.DEADLINE_DATE_BLOCK}


def test_emoji_required_for_emoji_rule():
    state = set_value(base_state(), tm.COMPLETION_EMOJI_BLOCK, "value", None)
    assert set(tm.parse_submission(state, TZ, NOW)[1]) == {tm.COMPLETION_EMOJI_BLOCK}


@pytest.mark.parametrize("bad", ["two words", "✅", "::", "a:b"])
def test_invalid_emoji_name(bad):
    state = set_value(base_state(), tm.COMPLETION_EMOJI_BLOCK, "value", bad)
    assert set(tm.parse_submission(state, TZ, NOW)[1]) == {tm.COMPLETION_EMOJI_BLOCK}


def test_emoji_name_is_normalised():
    state = set_value(base_state(), tm.COMPLETION_EMOJI_BLOCK, "value", "  :Thumbs_Up+1: ")
    draft, errors = tm.parse_submission(state, TZ, NOW)
    assert errors == {}
    assert draft.completion_rule == CompletionRule.only("thumbs_up+1")


def test_any_rule_ignores_emoji_field():
    state = base_state()
    any_option = next(
        o
        for o in block(tm.build_task_view(make_draft(), METADATA, TZ), tm.COMPLETION_KIND_BLOCK)[
            "element"
        ]["options"]
        if o["value"] == "any"
    )
    set_value(state, tm.COMPLETION_KIND_BLOCK, "selected_option", any_option)
    set_value(state, tm.COMPLETION_EMOJI_BLOCK, "value", "not an emoji!!")
    draft, errors = tm.parse_submission(state, TZ, NOW)
    assert errors == {}
    assert draft.completion_rule == CompletionRule.any_reaction()


def test_all_errors_collected():
    state = base_state()
    set_value(state, tm.DESCRIPTION_BLOCK, "value", "")
    set_value(state, tm.TARGETS_BLOCK, "selected_users", [])
    set_value(state, tm.DEADLINE_DATE_BLOCK, "selected_date", "2026-06-01")
    set_value(state, tm.COMPLETION_EMOJI_BLOCK, "value", "bad emoji")
    draft, errors = tm.parse_submission(state, TZ, NOW)
    assert draft is None
    assert set(errors) == {
        tm.DESCRIPTION_BLOCK,
        tm.TARGETS_BLOCK,
        tm.DEADLINE_DATE_BLOCK,
        tm.COMPLETION_EMOJI_BLOCK,
    }
    assert all(isinstance(message, str) and message for message in errors.values())


# --- deadline conversion ------------------------------------------------------------------


def deadline_for(date_text, time_text):
    state = base_state()
    set_value(state, tm.DEADLINE_DATE_BLOCK, "selected_date", date_text)
    set_value(state, tm.DEADLINE_TIME_BLOCK, "selected_time", time_text)
    draft, errors = tm.parse_submission(state, TZ, NOW)
    assert errors == {}
    return draft.deadline_utc


def test_date_only_means_2359_club_time():
    assert deadline_for("2027-01-09", None) == datetime(2027, 1, 10, 4, 59, tzinfo=UTC)


def test_no_date_no_time_means_no_deadline():
    assert deadline_for(None, None) is None


def test_dst_aware_conversion():
    # Toronto switches from EST (UTC-5) to EDT (UTC-4) on 2027-03-14.
    assert deadline_for("2027-03-13", "10:00") == datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    assert deadline_for("2027-03-14", "10:00") == datetime(2027, 3, 14, 14, 0, tzinfo=UTC)
