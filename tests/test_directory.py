import pytest
from slack_sdk.errors import SlackApiError

from app.slack_handlers.directory import SlackDirectory

BOT_ID = "UBOT"


class FakeResponse(dict):
    """Stands in for slack_sdk's SlackResponse, which also supports ["key"] and .get()."""


class FakeClient:
    def __init__(self, usergroup_error: bool = False):
        self.calls: list[tuple[str, dict]] = []
        self.usergroup_error = usergroup_error

    def conversations_members(self, **kwargs):
        self.calls.append(("conversations_members", kwargs))
        if kwargs["cursor"] == "":
            return FakeResponse(members=["U1", "U2"], response_metadata={"next_cursor": "page2"})
        assert kwargs["cursor"] == "page2"
        return FakeResponse(members=["U3"], response_metadata={"next_cursor": ""})

    def users_list(self, **kwargs):
        self.calls.append(("users_list", kwargs))
        if kwargs["cursor"] == "":
            return FakeResponse(
                members=[
                    {"id": "U1"},
                    {"id": "UROBOT", "is_bot": True},
                    {"id": "USLACKBOT", "is_bot": False},
                ],
                response_metadata={"next_cursor": "page2"},
            )
        # The last page omits response_metadata entirely.
        return FakeResponse(
            members=[
                {"id": "U2", "is_bot": False, "deleted": False},
                {"id": "UGONE", "deleted": True},
                {"id": BOT_ID, "is_bot": True},
            ]
        )

    def usergroups_users_list(self, **kwargs):
        self.calls.append(("usergroups_users_list", kwargs))
        if self.usergroup_error:
            raise SlackApiError("paid plan required", {"ok": False, "error": "paid_only"})
        return FakeResponse(users=["U1", "U2"])

    def count(self, method: str) -> int:
        return sum(1 for name, _ in self.calls if name == method)


def test_channel_members_follow_pagination():
    client = FakeClient()
    directory = SlackDirectory(client, BOT_ID)

    assert directory.channel_member_ids("C1") == ["U1", "U2", "U3"]
    assert [kw["cursor"] for name, kw in client.calls] == ["", "page2"]
    assert all(kw["channel"] == "C1" and kw["limit"] == 200 for _, kw in client.calls)


def test_is_human_excludes_bots_deleted_slackbot_and_self():
    directory = SlackDirectory(FakeClient(), BOT_ID)

    assert directory.is_human("U1")
    assert directory.is_human("U2")
    assert not directory.is_human("UROBOT")
    assert not directory.is_human("UGONE")
    assert not directory.is_human("USLACKBOT")
    assert not directory.is_human(BOT_ID)
    assert not directory.is_human("UNKNOWN")


def test_users_list_loaded_once_across_pages():
    client = FakeClient()
    directory = SlackDirectory(client, BOT_ID)

    for _ in range(5):
        directory.is_human("U1")
        directory.is_human("U2")

    # Two pages fetched during the first call, then never again.
    assert client.count("users_list") == 2
    assert [kw["cursor"] for name, kw in client.calls if name == "users_list"] == ["", "page2"]


def test_usergroup_members():
    client = FakeClient()
    assert SlackDirectory(client, BOT_ID).usergroup_member_ids("S1") == ["U1", "U2"]
    assert client.calls == [("usergroups_users_list", {"usergroup": "S1"})]


def test_usergroup_error_becomes_lookup_error():
    directory = SlackDirectory(FakeClient(usergroup_error=True), BOT_ID)

    with pytest.raises(LookupError) as info:
        directory.usergroup_member_ids("S1")
    assert isinstance(info.value.__cause__, SlackApiError)
