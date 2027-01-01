from pprint import pprint

from slack_bolt import App


def handle_track_message_shortcut(ack, shortcut, client):
    ack() 
    print("shortcut from user:", shortcut["user"]["id"])
    print("channel:", shortcut["channel"]["id"])
    print("message ts:", shortcut["message"]["ts"], "author:", shortcut["message"].get("user"))

    client.views_open(
        trigger_id=shortcut["trigger_id"],  # expires after 3 seconds
        view={
            "type": "modal",
            "callback_id": "track_task_submit",
            "title": {"type": "plain_text", "text": "Track message"},
            "submit": {"type": "plain_text", "text": "Submit"},
            "close": {"type": "plain_text", "text": "Cancel"},
            "blocks": [
                {
                    "type": "input",
                    "block_id": "input_c",
                    "label": {"type": "plain_text", "text": "Task title"},
                    "element": {"type": "plain_text_input", "action_id": "dreamy_input"},
                }
            ],
        },
    )


def handle_track_task_submit(ack, view):
    ack()  # closes the modal
    pprint(view["state"]["values"])
    # typed text itself lives one level deeper
    print("value:", view["state"]["values"]["input_c"]["dreamy_input"]["value"])


def register(app: App) -> None:
    app.shortcut("track_message")(handle_track_message_shortcut)
    app.view("track_task_submit")(handle_track_task_submit)
