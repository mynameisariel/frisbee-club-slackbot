"""Tests for the "Track this message" shortcut and its submit handler.

Slack is replaced by FakeClient (records calls, returns canned responses) and the draft
provider by FakeProvider. The database is a real SQLite file in tmp_path.
"""

import json
from datetime import UTC, datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest
from slack_bolt import App, BoltRequest
from slack_bolt.authorization import AuthorizeResult
from slack_sdk.errors import SlackApiError

from app.config import load_config
from app.db.connection import connect, migrate
from app.db.tasks import create_task, get_task_by_message, target_counts
from app.models import CompletionRule, TaskDraft
from app.slack_handlers import task_modal as tm
from app.slack_handlers import track_message as tmsg

CHANNEL = "C123"
TS = "1700000000.000100"
PERMALINK = "https://club.slack.com/archives/C123/p1700000000000100"
TZ = ZoneInfo("America/Toronto")


# --- fakes --------------------------------------------------------------------------------


class Recorder:
    """Stands in for ack/respond; appends to a shared `log` so call order can be checked."""

    def __init__(self, name, log):
        self.name = name
        self.log = log
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.log.append(self.name)
        self.calls.append((args, kwargs))


class FakeClient:
    def __init__(self, log, channel=None, reactions=None, permalink_error=False):
        self.log = log
        self.calls = []
        self.channel = channel or {"id": CHANNEL, "is_member": True}
        self.reactions = reactions or []
        self.permalink_error = permalink_error

    def _record(self, method, kwargs):
        self.log.append(method)
        self.calls.append((method, kwargs))

    def named(self, method):
        return [kwargs for name, kwargs in self.calls if name == method]

    def views_open(self, **kwargs):
        self._record("views_open", kwargs)
        return {"view": {"id": "V1"}}

    def views_update(self, **kwargs):
        self._record("views_update", kwargs)
        return {"view": {"id": kwargs["view_id"]}}

    def conversations_info(self, **kwargs):
        self._record("conversations_info", kwargs)
        if self.channel == "error":
            raise SlackApiError("channel_not_found", {"ok": False, "error": "channel_not_found"})
        return {"channel": self.channel}

    def reactions_get(self, **kwargs):
        self._record("reactions_get", kwargs)
        return {"message": {"reactions": self.reactions}}

    def chat_getPermalink(self, **kwargs):  # noqa: N802 (Slack's method name)
        self._record("chat_getPermalink", kwargs)
        if self.permalink_error:
            raise SlackApiError("message_not_found", {"ok": False, "error": "message_not_found"})
        return {"permalink": PERMALINK}

    def chat_postMessage(self, **kwargs):  # noqa: N802 (Slack's method name)
        self._record("chat_postMessage", kwargs)
        return {"ok": True}


def make_draft(**overrides) -> TaskDraft:
    fields = dict(
        description="Sign the waiver by Friday",
        deadline_utc=datetime(2030, 1, 10, 4, 59, tzinfo=UTC),  # Wed Jan 9 2030, 23:59 Toronto
        target_user_ids=("U1", "U2", "U3"),
        completion_rule=CompletionRule.only("white_check_mark"),
        template="waiver",
        notes=("Found 3 people",),
    )
    fields.update(overrides)
    return TaskDraft(**fields)


class FakeProvider:
    def __init__(self, draft=None):
        self.draft_to_return = draft or make_draft()
        self.calls = []

    def draft(self, message, directory, now):
        self.calls.append((message, directory, now))
        return self.draft_to_return


# --- fixtures -----------------------------------------------------------------------------


@pytest.fixture
def config(tmp_path):
    cfg = load_config(
        {
            "SLACK_BOT_TOKEN": "xoxb-test",
            "SLACK_APP_TOKEN": "xapp-test",
            "ADMIN_USER_IDS": "UADMIN",
            "DB_PATH": str(tmp_path / "t.db"),
        }
    )
    conn = connect(cfg.db_path)
    migrate(conn)
    conn.close()
    return cfg


@pytest.fixture
def log():
    return []


def db_task(config):
    conn = connect(config.db_path)
    try:
        row = get_task_by_message(conn, CHANNEL, TS)
        counts = target_counts(conn, row["id"]) if row else None
        return row, counts
    finally:
        conn.close()


def shortcut_payload(user="UADMIN"):
    return {
        "type": "message_action",
        "callback_id": "track_message",
        "trigger_id": "T-1",
        "user": {"id": user},
        "channel": {"id": CHANNEL},
        "message": {"ts": TS, "text": "Everyone sign the waiver", "user": "UAUTHOR"},
        "response_url": "https://hooks.slack.com/x",
    }


def run_shortcut(config, log, client, provider=None, user="UADMIN"):
    handlers = tmsg.TrackMessageHandlers(config, provider or FakeProvider())
    ack = Recorder("ack", log)
    respond = Recorder("respond", log)
    handlers.on_shortcut(
        ack=ack,
        shortcut=shortcut_payload(user),
        client=client,
        respond=respond,
        context={"bot_user_id": "UBOT"},
    )
    return ack, respond


def submitted_view(draft=None):
    view = tm.build_task_view(draft or make_draft(), tm.encode_metadata(CHANNEL, TS, "UAUTHOR"), TZ)
    values = {}
    for block in view["blocks"]:
        if block["type"] != "input":
            continue
        el = block["element"]
        key = {
            "plain_text_input": ("value", "initial_value"),
            "multi_users_select": ("selected_users", "initial_users"),
            "datepicker": ("selected_date", "initial_date"),
            "timepicker": ("selected_time", "initial_time"),
            "radio_buttons": ("selected_option", "initial_option"),
            "static_select": ("selected_option", "initial_option"),
        }[el["type"]]
        values[block["block_id"]] = {el["action_id"]: {"type": el["type"], key[0]: el.get(key[1])}}
    view["state"] = {"values": values}
    return view


def run_submit(config, log, client, view=None, user="UADMIN"):
    handlers = tmsg.TrackMessageHandlers(config, FakeProvider())
    ack = Recorder("ack", log)
    handlers.on_submit(
        ack=ack,
        body={"user": {"id": user}},
        view=view or submitted_view(),
        client=client,
        context={"bot_user_id": "UBOT"},
    )
    return ack


# --- shortcut -----------------------------------------------------------------------------


def test_shortcut_non_admin_gets_ephemeral_refusal(config, log):
    client = FakeClient(log)
    ack, respond = run_shortcut(config, log, client, user="USOMEONE")
    assert log == ["ack", "respond"]
    assert "Only club admins" in respond.calls[0][0][0]
    assert client.calls == []


def test_shortcut_already_tracked_reports_counts(config, log):
    conn = connect(config.db_path)
    task_id = create_task(
        conn,
        channel_id=CHANNEL,
        message_ts=TS,
        draft=make_draft(),
        created_by="UADMIN",
        already_done_ids={"U1"},
        now=datetime(2027, 1, 1, tzinfo=UTC),
    )
    conn.close()

    client = FakeClient(log)
    ack, respond = run_shortcut(config, log, client)
    assert log[0] == "ack"
    assert respond.calls[0][0][0] == f"Already tracked as task #{task_id} (1/3 done)."
    assert client.named("views_open") == []


@pytest.mark.parametrize("channel", [{"is_im": True}, {"is_mpim": True, "is_member": True}])
def test_shortcut_in_dm_shows_error_view(config, log, channel):
    client = FakeClient(log, channel=channel)
    provider = FakeProvider()
    run_shortcut(config, log, client, provider)
    (update,) = client.named("views_update")
    assert update["view_id"] == "V1"
    assert tmsg.DM_ERROR_TEXT in json.dumps(update["view"])
    assert provider.calls == []


@pytest.mark.parametrize("channel", [{"is_member": False}, "error"])
def test_shortcut_when_bot_not_in_channel_shows_invite_error(config, log, channel):
    client = FakeClient(log, channel=channel)
    provider = FakeProvider()
    run_shortcut(config, log, client, provider)
    (update,) = client.named("views_update")
    assert "/invite @Frisbee Bot" in update["view"]["blocks"][0]["text"]["text"]
    assert "callback_id" not in update["view"]
    assert provider.calls == []


def test_shortcut_happy_path_opens_loading_then_form(config, log):
    reactions = [
        {"name": "white_check_mark::skin-tone-3", "users": ["U1", "UOTHER"], "count": 2},
        {"name": "eyes", "users": ["U2"], "count": 1},  # doesn't count for an emoji rule
    ]
    client = FakeClient(log, reactions=reactions)
    provider = FakeProvider()
    ack, respond = run_shortcut(config, log, client, provider)

    assert log[0] == "ack"
    assert log.index("views_open") < log.index("views_update")
    assert respond.calls == []
    (opened,) = client.named("views_open")
    assert opened["trigger_id"] == "T-1"
    assert opened["view"] == tm.build_loading_view()

    assert client.named("reactions_get")[0] == {"channel": CHANNEL, "timestamp": TS, "full": True}

    (update,) = client.named("views_update")
    view = update["view"]
    assert update["view_id"] == "V1"
    assert view["callback_id"] == tm.CALLBACK_ID
    assert tm.decode_metadata(view["private_metadata"]) == {
        "channel_id": CHANNEL,
        "message_ts": TS,
        "author_id": "UAUTHOR",
    }
    notes = view["blocks"][0]["elements"][0]["text"]
    assert "Found 3 people" in notes
    assert "1 already reacted" in notes

    (message, directory, now) = provider.calls[0]
    assert message.channel_id == CHANNEL and message.ts == TS
    assert message.text == "Everyone sign the waiver" and message.author_id == "UAUTHOR"
    assert now.tzinfo is not None


def test_shortcut_no_reactions_adds_no_note(config, log):
    client = FakeClient(log)
    run_shortcut(config, log, client)
    view = client.named("views_update")[0]["view"]
    assert "already reacted" not in json.dumps(view)


def test_shortcut_survives_views_update_failure(config, log):
    class ClosedModalClient(FakeClient):
        def views_update(self, **kwargs):
            raise SlackApiError("not_found", {"ok": False, "error": "not_found"})

    run_shortcut(config, log, ClosedModalClient(log))  # must not raise


# --- submit -------------------------------------------------------------------------------


def test_submit_validation_errors_keep_modal_open(config, log):
    view = submitted_view()
    view["state"]["values"][tm.TARGETS_BLOCK][tm.TARGETS_ACTION]["selected_users"] = []
    client = FakeClient(log)
    ack = run_submit(config, log, client, view=view)

    assert log == ["ack"]
    kwargs = ack.calls[0][1]
    assert kwargs["response_action"] == "errors"
    assert tm.TARGETS_BLOCK in kwargs["errors"]
    assert db_task(config)[0] is None


def test_submit_non_admin_is_refused(config, log):
    client = FakeClient(log)
    ack = run_submit(config, log, client, user="USOMEONE")
    assert log == ["ack"]
    assert ack.calls[0][1] == {
        "response_action": "errors",
        "errors": {tm.DESCRIPTION_BLOCK: tmsg.NOT_ADMIN_TEXT},
    }
    assert db_task(config)[0] is None


def test_submit_happy_path_saves_task_and_dms_admin(config, log):
    reactions = [{"name": "white_check_mark", "users": ["U2", "UNOTTARGET"], "count": 2}]
    client = FakeClient(log, reactions=reactions)
    ack = run_submit(config, log, client)

    assert log[0] == "ack"
    assert ack.calls[0] == ((), {})  # plain ack closes the modal
    row, (done, total) = db_task(config)
    assert row["created_by"] == "UADMIN"
    assert (done, total) == (1, 3)

    (dm,) = client.named("chat_postMessage")
    assert dm["channel"] == "UADMIN"
    assert PERMALINK in dm["text"]
    assert "3 people, 1 already done" in dm["text"]


def test_submit_without_permalink_still_confirms(config, log):
    client = FakeClient(log, permalink_error=True)
    run_submit(config, log, client)
    (dm,) = client.named("chat_postMessage")
    assert "View announcement" not in dm["text"]
    assert db_task(config)[0] is not None


def test_duplicate_submit_dms_already_tracked(config, log):
    run_submit(config, log, FakeClient(log))
    client = FakeClient(log)
    run_submit(config, log, client)
    (dm,) = client.named("chat_postMessage")
    assert dm["text"] == "That message is already tracked."
    assert client.named("chat_getPermalink") == []


# --- confirmation_text --------------------------------------------------------------------


def test_confirmation_text_full():
    text = tmsg.confirmation_text(make_draft(), 7, 1, TZ, PERMALINK)
    assert text.startswith("Tracking *Sign the waiver by Friday* (task #7): 3 people, 1 already")
    assert "Deadline Wed Jan 9, 11:59 PM." in text
    assert "Done = :white_check_mark:." in text
    assert "Style: waiver." in text
    assert f"<{PERMALINK}|View announcement>" in text
    assert text.endswith("_Reminders start once the reminder engine is in (M4)._")


def test_confirmation_text_no_deadline_any_reaction_and_long_description():
    draft = make_draft(
        description="x" * 200 + "\nsecond line <b>",
        deadline_utc=None,
        completion_rule=CompletionRule.any_reaction(),
        target_user_ids=("U1",),
        template="payment",
    )
    text = tmsg.confirmation_text(draft, 1, 0, TZ, None)
    assert "No deadline" in text
    assert "Done = any reaction." in text
    assert "1 person, 0 already done" in text
    assert "second line" not in text
    assert "*" + "x" * 79 + "…*" in text
    assert "View announcement" not in text


def test_confirmation_text_escapes_mrkdwn():
    text = tmsg.confirmation_text(make_draft(description="Pay <now> & go"), 1, 0, TZ, None)
    assert "Pay &lt;now&gt; &amp; go" in text


# --- wiring into a real Bolt app ----------------------------------------------------------


def test_bolt_injects_arguments_into_bound_methods(config):
    """Dispatch a real view_submission through Bolt to prove bound-method handlers work."""
    app = App(
        signing_secret="secret",
        request_verification_enabled=False,
        # A custom authorize skips the auth.test network call Bolt makes for a plain token.
        authorize=lambda **kwargs: AuthorizeResult(
            enterprise_id=None, team_id="T1", bot_token="xoxb-test", bot_user_id="UBOT"
        ),
    )
    tmsg.register(app, config, FakeProvider())

    payload = {
        "type": "view_submission",
        "team": {"id": "T1"},
        "user": {"id": "USOMEONE", "team_id": "T1"},
        "api_app_id": "A1",
        "view": submitted_view(),
    }
    payload["view"]["id"] = "V1"
    request = BoltRequest(
        body="payload=" + quote(json.dumps(payload)),
        headers={"content-type": ["application/x-www-form-urlencoded"]},
    )
    response = app.dispatch(request)
    assert response.status == 200
    assert json.loads(response.body) == {
        "response_action": "errors",
        "errors": {tm.DESCRIPTION_BLOCK: tmsg.NOT_ADMIN_TEXT},
    }
