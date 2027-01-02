"""The "Track this message" message shortcut and the submit handler for its modal.

Flow: an admin picks "Track this message" on a channel message -> we open a loading modal,
ask the provider for a prefilled draft, and swap the modal to the editable form. When the
admin presses "Start tracking", we validate, save the task, and DM them a confirmation.

Bolt calls handlers with keyword arguments chosen BY PARAMETER NAME (ack, shortcut, body,
view, client, context, ...). A handler can't ask for our own `config` that way, so the
handlers are methods on a small class that holds config and provider. Bolt skips `self`
when it inspects a bound method's signature.
"""

import dataclasses
import logging
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from slack_sdk.errors import SlackApiError

from app.config import Config
from app.db.connection import connect
from app.db.tasks import create_task, get_task_by_message, target_counts
from app.models import CompletionRule, SourceMessage, TaskDraft
from app.providers.base import DraftProvider
from app.slack_handlers.directory import SlackDirectory
from app.slack_handlers.task_modal import (
    CALLBACK_ID,
    DESCRIPTION_BLOCK,
    build_error_view,
    build_loading_view,
    build_task_view,
    decode_metadata,
    encode_metadata,
    parse_submission,
)
from app.timeutils import utc_now

logger = logging.getLogger(__name__)

SHORTCUT_CALLBACK_ID = "track_message"  # must match the callback_id in the app manifest

NOT_ADMIN_TEXT = "Only club admins can track messages."
DM_ERROR_TEXT = "Tracking only works on messages in channels."
NOT_MEMBER_TEXT = "Invite me to this channel first: `/invite @Frisbee Bot`, then try again."
LOAD_FAILED_TEXT = "Something went wrong while preparing the task. Please try again."
MAX_SUMMARY_CHARS = 80


def reacted_user_ids(client, channel_id: str, message_ts: str, rule: CompletionRule) -> set[str]:
    """Everyone who has already reacted to the message in a way that counts as done."""
    # full=True asks for every reacting user, not just the first few per emoji.
    response = client.reactions_get(channel=channel_id, timestamp=message_ts, full=True)
    users: set[str] = set()
    for reaction in response["message"].get("reactions", []):
        if rule.matches(reaction["name"]):
            users.update(reaction.get("users", []))
    return users


def _escape_mrkdwn(text: str) -> str:
    # Slack mrkdwn treats &, < and > as control characters (links, mentions).
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _format_deadline(deadline_utc: datetime | None, tz: ZoneInfo) -> str:
    if deadline_utc is None:
        return "No deadline"
    local = deadline_utc.astimezone(tz)
    hour = local.hour % 12 or 12
    # Built by hand because strftime's "no leading zero" flag differs between OSes.
    return f"{local:%a %b} {local.day}, {hour}:{local:%M %p}"


def confirmation_text(
    draft: TaskDraft,
    task_id: int,
    done_count: int,
    tz: ZoneInfo,
    permalink: str | None,
) -> str:
    """The DM sent to the admin after a task is saved. Pure so it can be unit-tested."""
    first_line = draft.description.strip().splitlines()[0] if draft.description.strip() else ""
    if len(first_line) > MAX_SUMMARY_CHARS:
        first_line = first_line[: MAX_SUMMARY_CHARS - 1] + "…"
    total = len(draft.target_user_ids)
    people = "person" if total == 1 else "people"
    if draft.completion_rule.kind == "any":
        done_when = "any reaction"
    else:
        done_when = f":{draft.completion_rule.emoji}:"

    text = (
        f"Tracking *{_escape_mrkdwn(first_line)}* (task #{task_id}): "
        f"{total} {people}, {done_count} already done. "
        f"Deadline {_format_deadline(draft.deadline_utc, tz)}. "
        f"Done = {done_when}. Style: {draft.template}."
    )
    if permalink:
        text += f" <{permalink}|View announcement>"
    text += "\n_Reminders start once the reminder engine is in (M4)._"
    return text


class TrackMessageHandlers:
    def __init__(self, config: Config, provider: DraftProvider):
        self.config = config
        self.provider = provider

    # --- the shortcut -------------------------------------------------------------------

    def on_shortcut(self, ack, shortcut, client, respond, context):
        # Slack needs an ack within 3 seconds or the admin sees an error. For a shortcut,
        # ack() only says "got it"; it doesn't show anything to the user.
        ack()

        user_id = shortcut["user"]["id"]
        if not self.config.is_admin(user_id):
            logger.info("track_message refused for non-admin user=%s", user_id)
            # respond() posts via the shortcut's response_url; it is ephemeral by default
            # (only this user sees it).
            respond(NOT_ADMIN_TEXT)
            return

        channel_id = shortcut["channel"]["id"]
        message = shortcut["message"]
        message_ts = message["ts"]

        conn = connect(self.config.db_path)
        try:
            existing = get_task_by_message(conn, channel_id, message_ts)
            if existing is not None:
                done, total = target_counts(conn, existing["id"])
        finally:
            conn.close()
        if existing is not None:
            respond(f"Already tracked as task #{existing['id']} ({done}/{total} done).")
            return

        # The trigger_id expires about 3 seconds after the click, so open a cheap loading
        # modal right away and fill it in afterwards with views_update (which has no
        # such time limit, it only needs the view id).
        opened = client.views_open(trigger_id=shortcut["trigger_id"], view=build_loading_view())
        view_id = opened["view"]["id"]

        error = self._channel_problem(client, channel_id)
        if error:
            self._update(client, view_id, build_error_view(error))
            return

        author_id = message.get("user")
        try:
            draft = self._prepare_draft(client, context, channel_id, message_ts, message)
        except Exception as exc:
            # Don't leave the admin staring at "Preparing task…" forever.
            logger.warning("could not prepare draft: %s", _error_code(exc))
            self._update(client, view_id, build_error_view(LOAD_FAILED_TEXT))
            return

        metadata = encode_metadata(channel_id, message_ts, author_id)
        view = build_task_view(draft, metadata, self.config.club_timezone)
        self._update(client, view_id, view)

    def _channel_problem(self, client, channel_id: str) -> str | None:
        """Why we can't track messages in this channel, or None if we can."""
        try:
            channel = client.conversations_info(channel=channel_id)["channel"]
        except SlackApiError as exc:
            # Private channels the bot isn't in look like channel_not_found to us.
            logger.info("conversations.info failed: %s", _error_code(exc))
            return NOT_MEMBER_TEXT
        if channel.get("is_im") or channel.get("is_mpim"):
            return DM_ERROR_TEXT
        if not channel.get("is_member"):
            return NOT_MEMBER_TEXT
        return None

    def _prepare_draft(self, client, context, channel_id, message_ts, message) -> TaskDraft:
        source = SourceMessage(
            channel_id=channel_id,
            ts=message_ts,
            text=message.get("text", ""),
            author_id=message.get("user"),
        )
        # A fresh directory per shortcut: its user cache never refreshes.
        directory = SlackDirectory(client, context["bot_user_id"])
        draft = self.provider.draft(source, directory, utc_now())

        reacted = reacted_user_ids(client, channel_id, message_ts, draft.completion_rule)
        already = sum(1 for user_id in draft.target_user_ids if user_id in reacted)
        if already:
            draft = dataclasses.replace(draft, notes=draft.notes + (f"{already} already reacted",))
        return draft

    def _update(self, client, view_id: str, view: dict) -> None:
        try:
            client.views_update(view_id=view_id, view=view)
        except SlackApiError as exc:
            # Most likely the admin closed the modal before we finished.
            logger.warning("views.update failed: %s", _error_code(exc))

    # --- the modal's submit button --------------------------------------------------------

    def on_submit(self, ack, body, view, client, context):
        user_id = body["user"]["id"]
        # Check again on the server: never trust that only admins could reach this modal.
        if not self.config.is_admin(user_id):
            logger.info("track_task_submit refused for non-admin user=%s", user_id)
            ack(response_action="errors", errors={DESCRIPTION_BLOCK: NOT_ADMIN_TEXT})
            return

        meta = decode_metadata(view["private_metadata"])
        tz = self.config.club_timezone
        draft, errors = parse_submission(view["state"]["values"], tz, utc_now())
        if errors:
            # Keeps the modal open and shows each message under its field.
            ack(response_action="errors", errors=errors)
            return
        # A plain ack() closes the modal. From here on the admin can only hear from us by DM.
        ack()

        channel_id = meta["channel_id"]
        message_ts = meta["message_ts"]

        try:
            reacted = reacted_user_ids(client, channel_id, message_ts, draft.completion_rule)
        except SlackApiError as exc:
            logger.warning("reactions.get failed: %s", _error_code(exc))
            reacted = set()
        already_done = reacted & set(draft.target_user_ids)

        conn = connect(self.config.db_path)
        try:
            task_id = create_task(
                conn,
                channel_id=channel_id,
                message_ts=message_ts,
                draft=draft,
                created_by=user_id,
                already_done_ids=already_done,
                now=utc_now(),
            )
        except sqlite3.IntegrityError:
            # UNIQUE(channel_id, message_ts): someone tracked it while this form was open.
            self._dm(client, user_id, "That message is already tracked.")
            return
        finally:
            conn.close()

        try:
            permalink = client.chat_getPermalink(channel=channel_id, message_ts=message_ts)[
                "permalink"
            ]
        except SlackApiError as exc:
            logger.warning("chat.getPermalink failed: %s", _error_code(exc))
            permalink = None

        self._dm(
            client, user_id, confirmation_text(draft, task_id, len(already_done), tz, permalink)
        )
        logger.info(
            "task created id=%s admin=%s targets=%d done=%d",
            task_id,
            user_id,
            len(draft.target_user_ids),
            len(already_done),
        )

    def _dm(self, client, user_id: str, text: str) -> None:
        try:
            # Posting to a user ID delivers the message in the bot's DM with that user.
            client.chat_postMessage(channel=user_id, text=text)
        except SlackApiError as exc:
            logger.warning("DM to admin failed: %s", _error_code(exc))


def _error_code(exc: Exception) -> str:
    # Log only Slack's short error code (e.g. "not_in_channel"), never payloads or text.
    if isinstance(exc, SlackApiError):
        return str(exc.response.get("error", "unknown"))
    return type(exc).__name__


def register(app, config: Config, provider: DraftProvider) -> TrackMessageHandlers:
    handlers = TrackMessageHandlers(config, provider)
    app.shortcut(SHORTCUT_CALLBACK_ID)(handlers.on_shortcut)
    app.view(CALLBACK_ID)(handlers.on_submit)
    return handlers
