"""The Directory protocol (app/providers/base.py) backed by the real Slack Web API."""

from slack_sdk.errors import SlackApiError

# Slackbot is a built-in user whose is_bot is False, so it has to be excluded by ID.
SLACKBOT_USER_ID = "USLACKBOT"
PAGE_SIZE = 200  # Slack recommends no more than 200 items per page


def _next_cursor(response) -> str:
    # List methods paginate with a cursor. An empty (or missing) next_cursor means last page.
    return (response.get("response_metadata") or {}).get("next_cursor") or ""


class SlackDirectory:
    def __init__(self, client, bot_user_id: str):
        self._client = client  # a slack_sdk WebClient (Bolt passes one to every handler)
        self._bot_user_id = bot_user_id
        self._human_by_id: dict[str, bool] | None = None  # loaded on first is_human call

    def channel_member_ids(self, channel_id: str) -> list[str]:
        members: list[str] = []
        cursor = ""
        while True:
            response = self._client.conversations_members(
                channel=channel_id, cursor=cursor, limit=PAGE_SIZE
            )
            members.extend(response["members"])
            cursor = _next_cursor(response)
            if not cursor:
                return members

    def usergroup_member_ids(self, group_id: str) -> list[str]:
        try:
            response = self._client.usergroups_users_list(usergroup=group_id)
        except SlackApiError as error:
            # User groups are a paid-plan feature; free workspaces get an error here.
            raise LookupError(f"could not list members of user group {group_id}") from error
        return list(response["users"])

    def is_human(self, user_id: str) -> bool:
        if self._human_by_id is None:
            self._human_by_id = self._load_humans()
        return self._human_by_id.get(user_id, False)

    def _load_humans(self) -> dict[str, bool]:
        # One paginated users.list for the whole workspace instead of a users.info call per
        # person: a channel can have hundreds of members, and per-user calls would quickly hit
        # Slack's rate limits. A club workspace is small enough to hold in memory.
        human_by_id: dict[str, bool] = {}
        cursor = ""
        while True:
            response = self._client.users_list(cursor=cursor, limit=PAGE_SIZE)
            for user in response["members"]:
                user_id = user["id"]
                human_by_id[user_id] = (
                    not user.get("is_bot", False)
                    and not user.get("deleted", False)
                    and user_id != SLACKBOT_USER_ID
                    and user_id != self._bot_user_id
                )
            cursor = _next_cursor(response)
            if not cursor:
                return human_by_id
