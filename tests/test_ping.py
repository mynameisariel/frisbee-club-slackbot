from app.slack_handlers import commands


class Recorder:
    """Stands in for Bolt's ack/respond callables and remembers how it was called."""

    def __init__(self):
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))


def test_ping_acks_then_responds_pong():
    order = []
    ack = Recorder()
    respond = Recorder()

    def tracking_ack(*a, **kw):
        order.append("ack")
        ack(*a, **kw)

    def tracking_respond(*a, **kw):
        order.append("respond")
        respond(*a, **kw)

    commands.handle_ping(ack=tracking_ack, respond=tracking_respond, command={"user_id": "U1"})

    assert order == ["ack", "respond"]
    assert "pong" in respond.calls[0][0][0]


class FakeApp:
    def __init__(self):
        self.commands = {}

    def command(self, name):
        def decorator(func):
            self.commands[name] = func
            return func

        return decorator


def test_register_wires_ping():
    app = FakeApp()
    commands.register(app)
    assert app.commands["/ping"] is commands.handle_ping
