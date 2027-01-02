"""Build and read the "Track message" modal. Pure functions: no Slack calls here.

Slack modals are plain JSON ("views"). The handler opens one with views_open, and when the
admin presses submit Slack sends back view["state"]["values"], shaped like
{block_id: {action_id: {...element-specific keys...}}}. parse_submission turns that back
into a TaskDraft.
"""

import json
import re
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from app.models import TEMPLATES, CompletionRule, TaskDraft

CALLBACK_ID = "track_task_submit"

# Each input block needs a block_id and its element an action_id; both are how we find the
# admin's answers in view["state"]["values"] after submit.
DESCRIPTION_BLOCK = "description"
DESCRIPTION_ACTION = "description_input"
TARGETS_BLOCK = "targets"
TARGETS_ACTION = "targets_select"
DEADLINE_DATE_BLOCK = "deadline_date"
DEADLINE_DATE_ACTION = "deadline_date_picker"
DEADLINE_TIME_BLOCK = "deadline_time"
DEADLINE_TIME_ACTION = "deadline_time_picker"
COMPLETION_KIND_BLOCK = "completion_kind"
COMPLETION_KIND_ACTION = "completion_kind_radio"
COMPLETION_EMOJI_BLOCK = "completion_emoji"
COMPLETION_EMOJI_ACTION = "completion_emoji_input"
TEMPLATE_BLOCK = "template"
TEMPLATE_ACTION = "template_select"

TITLE = "Track message"  # Slack limits modal titles to 24 characters
MAX_METADATA_CHARS = 3000  # Slack's limit for private_metadata
MAX_DESCRIPTION_CHARS = 3000
MAX_TEXT_CHARS = 3000  # limit for a single text object (used for the notes line)

DATE_ONLY_TIME = time(23, 59)  # a date without a time means "by the end of that day"

TEMPLATE_LABELS = {"waiver": "Waiver", "payment": "Payment"}
COMPLETION_KIND_LABELS = {"emoji": "Only this emoji", "any": "Any reaction"}

_EMOJI_NAME = re.compile(r"^[a-z0-9_+\-']+$")


def _plain(text: str) -> dict:
    return {"type": "plain_text", "text": text}


def _option(label: str, value: str) -> dict:
    # Slack only accepts initial_option if it is exactly equal to one of the element's
    # options, so every option is built by this one function.
    return {"text": _plain(label), "value": value}


# --- private_metadata ---------------------------------------------------------------------


def encode_metadata(channel_id: str, message_ts: str, author_id: str | None) -> str:
    """Pack the tracked message's identity into the view's private_metadata string.

    private_metadata is invisible to the user and comes back unchanged on submit, which is
    how the submit handler knows which message the modal was about.
    """
    text = json.dumps({"channel_id": channel_id, "message_ts": message_ts, "author_id": author_id})
    if len(text) > MAX_METADATA_CHARS:
        raise ValueError("private_metadata is longer than Slack allows")
    return text


def decode_metadata(text: str) -> dict:
    return json.loads(text)


# --- views without a form -----------------------------------------------------------------


def _message_view(text: str) -> dict:
    # No "submit" key: a modal without input blocks must not have a submit button.
    return {
        "type": "modal",
        "title": _plain(TITLE),
        "close": _plain("Close"),
        "blocks": [{"type": "section", "text": _plain(text)}],
    }


def build_loading_view() -> dict:
    """Shown immediately, because the trigger_id expires 3 seconds after the shortcut."""
    return _message_view("Preparing task…")


def build_error_view(text: str) -> dict:
    return _message_view(text)


# --- the task form ------------------------------------------------------------------------


def build_task_view(draft: TaskDraft, private_metadata: str, tz: ZoneInfo) -> dict:
    """The editable form, prefilled from the draft.

    Slack rejects initial_* keys whose value is empty or null, so each one is only added
    when there is something to prefill.
    """
    blocks: list[dict] = []

    if draft.notes:
        notes = " · ".join(draft.notes)[:MAX_TEXT_CHARS]
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": notes}]})

    description = {
        "type": "plain_text_input",
        "action_id": DESCRIPTION_ACTION,
        "multiline": True,
        "max_length": MAX_DESCRIPTION_CHARS,
    }
    if draft.description:
        description["initial_value"] = draft.description[:MAX_DESCRIPTION_CHARS]
    blocks.append(_input_block(DESCRIPTION_BLOCK, "Task", description))

    targets = {"type": "multi_users_select", "action_id": TARGETS_ACTION}
    if draft.target_user_ids:
        targets["initial_users"] = list(draft.target_user_ids)
    blocks.append(_input_block(TARGETS_BLOCK, "Who needs to do it", targets))

    date_picker = {"type": "datepicker", "action_id": DEADLINE_DATE_ACTION}
    # The timepicker's "timezone" makes Slack show and return times in club time, instead of
    # in whatever zone the admin's own Slack profile uses.
    time_picker = {"type": "timepicker", "action_id": DEADLINE_TIME_ACTION, "timezone": tz.key}
    if draft.deadline_utc is not None:
        local = draft.deadline_utc.astimezone(tz)
        date_picker["initial_date"] = local.date().isoformat()  # "YYYY-MM-DD"
        time_picker["initial_time"] = local.strftime("%H:%M")
    blocks.append(_input_block(DEADLINE_DATE_BLOCK, "Deadline date", date_picker, optional=True))
    blocks.append(
        _input_block(
            DEADLINE_TIME_BLOCK,
            "Deadline time",
            time_picker,
            optional=True,
            hint="Leave empty for 23:59 on the deadline date.",
        )
    )

    kind_options = {k: _option(label, k) for k, label in COMPLETION_KIND_LABELS.items()}
    kind = {
        "type": "radio_buttons",
        "action_id": COMPLETION_KIND_ACTION,
        "options": list(kind_options.values()),
        "initial_option": kind_options[draft.completion_rule.kind],
    }
    blocks.append(_input_block(COMPLETION_KIND_BLOCK, "Done when they react with", kind))

    emoji = {"type": "plain_text_input", "action_id": COMPLETION_EMOJI_ACTION}
    if draft.completion_rule.kind == "emoji" and draft.completion_rule.emoji:
        emoji["initial_value"] = draft.completion_rule.emoji
    blocks.append(
        _input_block(
            COMPLETION_EMOJI_BLOCK,
            "Emoji",
            emoji,
            optional=True,
            hint="Emoji name, e.g. white_check_mark",
        )
    )

    template_options = {t: _option(TEMPLATE_LABELS[t], t) for t in TEMPLATES}
    template = {
        "type": "static_select",
        "action_id": TEMPLATE_ACTION,
        "options": list(template_options.values()),
        "initial_option": template_options[draft.template],
    }
    blocks.append(_input_block(TEMPLATE_BLOCK, "Reminder template", template))

    return {
        "type": "modal",
        "callback_id": CALLBACK_ID,
        "title": _plain(TITLE),
        "submit": _plain("Start tracking"),
        "close": _plain("Cancel"),
        "private_metadata": private_metadata,
        "blocks": blocks,
    }


def _input_block(
    block_id: str, label: str, element: dict, optional: bool = False, hint: str | None = None
) -> dict:
    block = {"type": "input", "block_id": block_id, "label": _plain(label), "element": element}
    if optional:
        block["optional"] = True
    if hint:
        block["hint"] = _plain(hint)
    return block


# --- reading a submission -----------------------------------------------------------------


def parse_submission(
    state_values: dict, tz: ZoneInfo, now: datetime
) -> tuple[TaskDraft | None, dict[str, str]]:
    """Turn view["state"]["values"] into a TaskDraft, or collect errors per block_id.

    The errors dict is what ack(response_action="errors", errors=...) expects: Slack then
    shows each message under the matching block and keeps the modal open.
    """
    errors: dict[str, str] = {}

    def field(block_id: str, action_id: str) -> dict:
        # Empty optional fields can come back as None values, so every lookup is defensive.
        return state_values.get(block_id, {}).get(action_id) or {}

    description = (field(DESCRIPTION_BLOCK, DESCRIPTION_ACTION).get("value") or "").strip()
    if not description:
        errors[DESCRIPTION_BLOCK] = "Describe what people need to do."

    targets = tuple(field(TARGETS_BLOCK, TARGETS_ACTION).get("selected_users") or [])
    if not targets:
        errors[TARGETS_BLOCK] = "Pick at least one person."

    deadline_utc = _parse_deadline(
        field(DEADLINE_DATE_BLOCK, DEADLINE_DATE_ACTION).get("selected_date"),
        field(DEADLINE_TIME_BLOCK, DEADLINE_TIME_ACTION).get("selected_time"),
        tz,
        now,
        errors,
    )

    rule = None
    kind_option = field(COMPLETION_KIND_BLOCK, COMPLETION_KIND_ACTION).get("selected_option")
    kind = kind_option["value"] if kind_option else None
    if kind == "any":
        rule = CompletionRule.any_reaction()  # the emoji field is ignored
    elif kind == "emoji":
        raw = field(COMPLETION_EMOJI_BLOCK, COMPLETION_EMOJI_ACTION).get("value") or ""
        # Accept ":White_Check_Mark: " as well as "white_check_mark".
        name = raw.strip().strip(":").strip().lower()
        if not name:
            errors[COMPLETION_EMOJI_BLOCK] = "Enter the emoji name people should react with."
        elif not _EMOJI_NAME.match(name):
            errors[COMPLETION_EMOJI_BLOCK] = "That doesn't look like an emoji name."
        else:
            rule = CompletionRule.only(name)
    else:
        errors[COMPLETION_KIND_BLOCK] = "Choose how a task counts as done."

    template_option = field(TEMPLATE_BLOCK, TEMPLATE_ACTION).get("selected_option")
    template = template_option["value"] if template_option else None
    if template not in TEMPLATES:
        errors[TEMPLATE_BLOCK] = "Choose a template."

    if errors:
        return None, errors
    draft = TaskDraft(
        description=description,
        deadline_utc=deadline_utc,
        target_user_ids=targets,
        completion_rule=rule,
        template=template,
        notes=(),
    )
    return draft, {}


def _parse_deadline(
    date_text: str | None,
    time_text: str | None,
    tz: ZoneInfo,
    now: datetime,
    errors: dict[str, str],
) -> datetime | None:
    if not date_text:
        if time_text:
            errors[DEADLINE_TIME_BLOCK] = "Pick a date too, or clear the time."
        return None

    day = date.fromisoformat(date_text)  # datepicker sends "YYYY-MM-DD"
    at = time.fromisoformat(time_text) if time_text else DATE_ONLY_TIME  # timepicker: "HH:MM"
    # Attaching a ZoneInfo (rather than a fixed offset) picks the right UTC offset for that
    # date, so deadlines on either side of a DST change convert correctly.
    deadline_utc = datetime.combine(day, at, tzinfo=tz).astimezone(UTC)
    if deadline_utc <= now:
        errors[DEADLINE_DATE_BLOCK] = "The deadline must be in the future."
    return deadline_utc
