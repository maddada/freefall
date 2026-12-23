"""Typed text never reaches a file or a log, only its length and a kind.

Each test types a password the user confirmed, a card number and plain text, then
reads every file the brain wrote in its data folder, and everything it
printed (the app keeps that as brain.log), and finds none of the three.
The planner is the fake provider; the session is a FixtureApp element table
in Background mode. Nothing is typed into a real app and no model is called.
"""

import asyncio
import json
from contextlib import closing
from pathlib import Path

from freefall import typed_text
from freefall.brain.loop import typed_kind
from freefall.clock import SessionClock
from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server import Hub
from freefall.server.dispatch import RECOVERY_HINTS
from freefall.tasks import TaskStore
from freefall.telemetry import Telemetry, read_run

from brain_host import as_brain_host
from test_cli_task_history import run_request
from test_server import frame, send, until
from ws_test_server import socket_dir, ws_connection

PASSWORD = "Tr0ub4dor&3-horse"
CARD = "4111 1111 1111 1111"
PLAIN = "lunch with Priya at noon"
VALUES = (PASSWORD, CARD, PLAIN)


def forms(value):
    """The ways a value could sit in a file: as written, JSON-escaped, a card without spaces."""
    out = {value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]}
    if value == CARD:
        out.add(CARD.replace(" ", ""))
    return out


def leaks(folder: Path, printed: str = "") -> list[str]:
    found = []
    files = [p for p in folder.rglob("*") if p.is_file()]
    assert files, "the brain wrote nothing; the test would prove nothing"
    for p in files:
        data = p.read_bytes()
        for v in VALUES:
            found += [f"{p.name}: {f!r}" for f in forms(v) if f.encode() in data]
    for line in printed.splitlines():
        found += [f"output: {line!r}" for v in VALUES for f in forms(v) if f in line]
    return found


# ------------------------------------------------------------ the scrubber
def test_type_lines_keep_only_length_and_kind():
    s = typed_text.scrub
    assert s('type "hunter2"') == "type [typed 7 chars: text]"
    assert s('type #3 "hunter2" (ok)') == "type #3 [typed 7 chars: text] (ok)"
    assert s("write: “smart quotes”") == "write [typed 12 chars: text]"
    assert s('cmd 1.2  type "unterminated') == "cmd 1.2  type [typed 12 chars: text]"
    assert s(f'type "{CARD}"') == "type [typed 19 chars: card number]"
    assert s("rejected: 'type \"abc\"' (too long)") == "rejected: 'type [typed 3 chars: text]' (too long)"
    assert s("press cmd+t") == "press cmd+t" and s("") == "" and s(None) is None
    # Already scrubbed text stays as it is.
    assert s("type [typed 7 chars: text]") == "type [typed 7 chars: text]"


def test_a_remembered_value_is_scrubbed_wherever_it_appears():
    typed_text.remember(PASSWORD, "password")
    out = typed_text.scrub(f"done: signed in with {PASSWORD}, then {PASSWORD}!")
    assert PASSWORD not in out and out.count("[typed 17 chars: password]") == 2
    # A weaker kind never replaces a stronger one for the same value.
    typed_text.remember(PASSWORD, "text")
    assert typed_text.scrub(PASSWORD) == "[typed 17 chars: password]"
    # Short values only as a whole word; one or two characters only in type lines.
    typed_text.remember("done")
    typed_text.remember("ok")
    assert typed_text.scrub("undone, done.") == "undone, [typed 4 chars: text]."
    assert typed_text.scrub("ok then") == "ok then" and typed_text.scrub('type "ok"') == "type [typed 2 chars: text]"
    assert typed_text.scrub_obj({"a": [PASSWORD, 3, ("x", PASSWORD)]}) == {
        "a": ["[typed 17 chars: password]", 3, ["x", "[typed 17 chars: password]"]]
    }


def test_the_kind_comes_from_the_gate_reason():
    assert typed_kind("always asks: credentials: the focused field is a password field, or could not be read") == (
        "password"
    )
    assert typed_kind('always asks: credentials: field "Username"') == "credential"
    assert typed_kind('always asks: payment: field "CVV"') == "payment"
    assert typed_kind("") == "text" and typed_kind(None) == "text"
    assert typed_text.kind_of("4111 1111 1111 1112") == "text"  # fails the card checksum


def test_telemetry_and_task_store_write_no_value(tmp_path):
    typed_text.remember(PASSWORD, "password")

    class Parsed:  # an object telemetry writes as its str()
        def __str__(self):
            return f'Command(type, text="{PASSWORD}")'

    tele = Telemetry(tmp_path / "runs", SessionClock(), session_id="20261222-101010-abcdef")
    tele.event("turn_done", text=f'type "{CARD}"\ntype "{PLAIN}"', p=Parsed(), nested={"x": [PASSWORD]})
    tele.close()
    store = TaskStore(tmp_path / "tasks.sqlite")
    task = store.add("log in to FixtureApp", activate=True)
    note = f'instant: type "{PLAIN}", signed in with {PASSWORD}'
    store.note(note)
    # This process's planner reads the note whole; the file holds its lengths.
    assert store.notes(task.id) == [note]
    store.close()
    assert leaks(tmp_path) == []
    with closing(TaskStore(tmp_path / "tasks.sqlite")) as again:  # a later process reads the file
        assert again.notes(task.id) == [
            "instant: type [typed 24 chars: text], signed in with [typed 17 chars: password]"
        ]
    (event,) = read_run(tele.path)
    assert event["type"] == "turn_done" and "[typed 19 chars: card number]" in event["text"]


def test_titles_are_never_scrubbed_with_typed_values(tmp_path):
    # The user's request is stored as asked, in memory and on disk: a task
    # is re-run from its title (task.activate, History's Replay).
    typed_text.remember(PLAIN)
    title = f"email Priya: {PLAIN} is confirmed"
    for store in (TaskStore(), TaskStore(tmp_path / "tasks.sqlite")):
        with closing(store):
            t = store.add(title, activate=True)
            assert store.get(t.id).title == title and store.summary().count(title) == 1
    # A store in memory (the app's brain) keeps notes as written too: the app
    # shows them and scrubs typed values when it writes its history.
    with closing(TaskStore()) as memory:
        memory.note(f"typed {PLAIN}")
        assert memory.notes() == [f"typed {PLAIN}"]


def test_typed_events_print_as_their_length():
    # "posted:" lines and released input: a 20-character chunk of a typed
    # line is printed as its length, never as text.
    from freefall.act.events import OSEvent

    assert OSEvent("unicode", text="sam@example.com\nhunt").describe() == "unicode(20 chars)"
    assert OSEvent("unicode", text="x").describe() == "unicode(1 char)"


def test_unquoted_type_lines_are_scrubbed_where_a_command_stands():
    s = typed_text.scrub
    assert s("type hunter2x") == "type [typed 8 chars: text]"
    assert s("type: hunter2x") == "type [typed 8 chars: text]"
    assert s("type #3 hunter2x") == "type #3 [typed 8 chars: text]"
    assert s("confirm: type hunter2x") == "confirm: type [typed 8 chars: text]"
    assert s("cmd 1.2  type ok") == "cmd 1.2  type [typed 2 chars: text]"
    assert s("- write hi") == "- write [typed 2 chars: text]"
    # Prose and an already scrubbed line stay.
    for kept in ("Type the query into the box", "the type of field is unknown", "type [typed 7 chars: text]"):
        assert s(kept) == kept


def test_scrubbed_console_passes_text_on_without_values():
    import io

    inner = io.StringIO()
    out = typed_text.ScrubbedStream(inner)
    out.write(f'cmd 1.1  type "{PLAIN}"\n')
    assert inner.getvalue() == "cmd 1.1  type [typed 24 chars: text]\n" and out.getvalue() == inner.getvalue()


def test_recovery_hint_tells_the_planner_how_to_type_into_a_password_field():
    # Background mode refuses to focus a password field (it would bring the
    # app forward); the planner kept retrying type #N on that row.
    assert "for a password field, click it, then type" in RECOVERY_HINTS["background_focus"]


# ------------------------------------------------------- the command line
def test_cli_run_writes_no_typed_value(monkeypatch, tmp_path, capfd):
    script = (
        f'type "{PASSWORD}"\ntype "{CARD}"\ntype "{PLAIN}"\nnote "used {PASSWORD} and {CARD}"\ndone "typed {PLAIN}"\n'
    )
    run_request(monkeypatch, tmp_path, "fill in the form", script)
    out = capfd.readouterr()
    assert leaks(tmp_path, out.out + out.err) == []
    assert any(p.suffix == ".jsonl" for p in (tmp_path / "runs").iterdir())
    assert (tmp_path / "tasks.sqlite").exists()
    logged = "".join(p.read_text() for p in (tmp_path / "runs").iterdir())
    assert "[typed 17 chars: " in logged and "[typed 19 chars: card number]" in logged
    assert "[typed 24 chars: text]" in out.out  # what the terminal shows


# ------------------------------------------- the app's brain, FixtureApp
def el(n, role, title):
    return dict(n=n, role=role, title=title, x=4, y=2 + 8 * n, w=40, h=6)


ELEMENTS = [
    el(1, "AXSecureTextField", ""),
    el(2, "AXTextField", "Card number"),
    el(3, "AXTextField", "Notes"),
]


def test_app_session_writes_no_typed_value(monkeypatch, tmp_path, capfd):
    """Background session for FixtureApp: the user says yes to the password
    and the card number; the brain sends each value to the client (it must,
    to type it), and writes none of them down."""
    as_brain_host(monkeypatch, "macos")

    class Planner(FakeProvider):
        async def stream(self, *a, **kw):
            for line in (
                f'type #1 "{PASSWORD}"',
                f'type #2 "{CARD}"',
                f'type #3 "{PLAIN}"',
                f'done "signed in with {PASSWORD}, paid with {CARD}"',
            ):
                yield line + "\n"

    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: Planner())
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")  # stand-in: the task's start checks a key is set
    cfg = Config(
        provider="fake",
        decider="fake",
        stt="fake:search",
        data_dir=str(tmp_path),
        runs_dir=str(tmp_path / "runs"),
        log_sessions=True,
    )
    sent, asked = [], []

    async def run():
        hub = Hub(cfg)
        with socket_dir() as sock:
            async with ws_connection(hub.websocket, sock + "/ws") as ws:
                await send(
                    ws,
                    "session.create",
                    mode="background",
                    modes=["dry-run", "background", "drive"],
                    target_app="FixtureApp",
                    platform="macos",
                )
                await until(ws, "session.created")
                await ws.send(frame())
                await send(ws, "media.frame.meta", seq=17, display=7)
                s = next(iter(hub.sessions))
                await s.ring.wait_first()
                s.cfg.provider = "openrouter:test/planner"
                await send(ws, "ax.elements", table="t1", frame_seq=17, frame=[128, 96], elements=ELEMENTS)
                await asyncio.sleep(0.05)
                await send(ws, "input.text.append", text="sign in to FixtureApp and pay")
                async with asyncio.timeout(10):
                    while True:
                        event = json.loads(await ws.recv())
                        kind, data = event["type"], event["data"]
                        if kind == "confirm.request":
                            asked.append(data["summary"])
                            await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                        elif kind == "computer.commands":
                            for c in data["cmds"]:
                                sent.append(c)
                                await send(
                                    ws,
                                    "computer.command.results",
                                    results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)],
                                )
                        elif kind == "task.updated" and data.get("state") == "done":
                            break
                hub_sessions = list(hub.sessions)
                for x in hub_sessions:
                    if x.telemetry:
                        x.telemetry.close()

    asyncio.run(run())
    lines = [c["line"] for c in sent]
    # The client got the values (it types them), the password only with the user's yes.
    assert f'type #1 "{PASSWORD}"' in lines and f'type #2 "{CARD}"' in lines and f'type #3 "{PLAIN}"' in lines
    assert next(c for c in sent if c["line"].startswith("type #1")).get("confirmed") is True
    assert len(asked) >= 2  # the password and the card number asked first
    out = capfd.readouterr()
    assert leaks(tmp_path, out.out + out.err) == []
    logged = "".join(p.read_text() for p in (tmp_path / "runs").iterdir())
    assert "[typed 17 chars: password]" in logged or "[typed 17 chars: credential]" in logged
    assert "[typed 19 chars: card number]" in logged and "[typed 24 chars: text]" in logged
