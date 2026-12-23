"""Sends, repeated batches and drawings in the planner loop (public #95).

Live, in Drive mode: a WhatsApp task typed and sent the same message in three
turns after the model said done; a drawing task drew the same circle three
times; a skip-ad task only drew a box and said "Skipped the ad."."""

import asyncio

import brain_host
import pytest

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig
from freefall.brain.loop import is_search_field
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate, Verdict
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

DISPLAY = DisplayGeometry(0, 0.0, 0.0, 1280.0, 831.0, 2.0)


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    """Cmd+Return sends on a Mac and not on Windows: these run as a Mac brain
    with a macOS gate on every runner (#283)."""
    brain_host.as_brain_host(monkeypatch, "macos")


WHATSAPP = "Open WhatsApp, look for Sam, and send him a message that this has been sent from Freefall."


def _brain(script, answers=(), confirmations=False, step_done=0.1, **cfg):
    """A live brain whose gate asks through a recorded callback. Confirmations
    off by default, as many users run: the gate's usual asks become allows, so
    only the resend check asks."""
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    backend = DryRunBackend()
    ks = KillSwitch()
    decider = FakeDecider({"risk": 0, "step_done": step_done})
    asked: list[tuple[str, str]] = []
    replies = iter(answers)

    async def confirm(cmd, verdict: Verdict) -> bool:
        asked.append((cmd.as_written, verdict.reason))
        return next(replies, False)

    brain = Brain(
        provider=FakeProvider(script=script, chunk=5),
        decider=decider,
        ring=ring,
        executor=Executor(backend, clock, ks),
        gate=SafetyGate(
            decider, live=True, confirm=confirm, confirmations=confirmations, mode="mutating", platform="macos"
        ),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(**{"max_turns": 3, "dry_run": False, "app_response_timeout_s": 0.01, **cfg}),
        printer=lambda msg: None,
    )
    return brain, backend, asked, ks


def _returns(backend):
    return sum(e.kind == "key_down" and e.key == "return" for e in backend.posted)


def _whatsapp_turn(n: int) -> str:
    # As in the live run: each turn clicks a slightly different row, so the
    # batches differ and the repeat guard alone does not catch them.
    text = ["This has been sent from Freefall.", "this has been sent from Freefall", "this has been sent"][n]
    return f'click 281 {182 + 60 * n}\ntype "{text}"\npress return\ndone "Message sent to Sam"\n'


def test_whatsapp_replay_only_the_first_send_goes_out_without_a_yes():
    """Three turns each ask to send. The first goes out; the second asks and
    the user says yes; the third asks again and the user says no."""
    brain, backend, asked, _ = _brain([_whatsapp_turn(n) for n in range(3)], answers=[True, False])
    result = asyncio.run(brain.run(WHATSAPP))
    assert _returns(backend) == 2  # the first send, and the second after a yes
    assert [line for line, _ in asked] == ["press return", "press return"]
    assert all("sends again" in why and "turn 1" in why for _, why in asked)
    assert result.status == "stopped"


def test_whatsapp_replay_a_no_stops_the_run_with_a_clear_reason():
    brain, backend, asked, ks = _brain([_whatsapp_turn(n) for n in range(3)])
    result = asyncio.run(brain.run(WHATSAPP))
    assert _returns(backend) == 1 and len(asked) == 1
    assert result.status == "stopped" and "not sent again" in (ks.reason or "")


@pytest.mark.parametrize("confirmations", [False, True])
def test_the_same_send_in_one_turn_asks_again(confirmations):
    """Within one task an identical send to the same place asks again, even
    in the same turn and even after the first was approved."""
    script = 'type "hello"\npress return\ntype "hello"\npress return\ndone "sent"\n'
    brain, backend, asked, _ = _brain([script], answers=[True, True, True], confirmations=confirmations, max_turns=1)
    asyncio.run(brain.run("send hello to Sam"))
    resend = [why for _, why in asked if "sends again" in why]
    assert len(resend) == 1 and "same message" in resend[0]
    assert _returns(backend) == 2


def test_a_contact_search_and_the_message_are_two_sends_in_one_turn():
    script = 'type "Sam"\npress return\ntype "hello"\npress return\ndone "sent"\n'
    brain, backend, asked, _ = _brain([script], step_done=0.9, max_turns=1, early_done_threshold=None)
    asyncio.run(brain.run("send hello to Sam on WhatsApp"))
    assert asked == [] and _returns(backend) == 2


@pytest.mark.parametrize(
    "first, second",
    [
        ('type "hi"\npress cmd+return\n', 'type "hey"\npress cmd+return\n'),
        ('type "hi\\n"\n', 'type "hey\\n"\n'),
    ],
)
def test_cmd_return_and_typed_line_breaks_are_sends(first, second):
    brain, _, asked, _ = _brain([first, second], max_turns=2)
    asyncio.run(brain.run("reply to the email from Alex"))
    assert len(asked) == 1 and "sends again" in asked[0][1]


def test_return_with_nothing_typed_outside_a_chat_task_never_asks_again():
    """Return after typing is a send in any app (a browser chat has the
    browser's name); a bare Return outside a chat task (open the selected
    file) is not."""
    brain, backend, asked, _ = _brain(["click 10 10\npress return\n", "click 10 30\npress return\n"], max_turns=2)
    asyncio.run(brain.run("open the report file, then the notes file"))
    assert asked == [] and _returns(backend) == 2


def test_a_send_button_click_is_a_send():
    """A click on an element named Send counts, through the element table."""
    brain, _, asked, _ = _brain(['type "a"\nclick 100 100\n', 'type "b"\nclick 100 100\n'], max_turns=2)
    send = {"role": "AXButton", "title": "Send", "x": 90, "y": 90, "w": 20, "h": 20}
    brain._hit = lambda x, y: send if (x, y) == (100, 100) else None
    brain.notes_app = lambda: "WhatsApp"  # the chat app, not the task, says this is a chat
    asyncio.run(brain.run("tell Sam it works"))
    assert len(asked) == 1 and "sends again" in asked[0][1]


def test_return_in_a_search_field_is_not_a_send():
    brain, _, asked, _ = _brain(['type "a"\npress return\n', 'type "b"\npress return\n'], max_turns=2)
    brain._focused = lambda: [{"role": "AXSearchField", "title": "Search"}]
    asyncio.run(brain.run("send Sam a message"))
    assert asked == []


def test_a_box_alone_does_not_do_an_action_task():
    """Live: `box ... "Skip ad"` then done "Skipped the ad.", accepted."""
    brain, _, _, _ = _brain(['box 853 530 77 21 "Skip ad"\ndone "Skipped the ad."\n'], step_done=0.9)
    result = asyncio.run(brain.run("Hey, can you skip the ad, please?"))
    # Refused each turn, then the third copy of the box is skipped: stuck.
    assert result.status == "stuck" and result.turns == 3
    feedback = brain.provider.calls[1]["messages"][1].content
    assert "you only drew on the screen" in feedback


def test_a_drawing_is_the_answer_to_a_show_task():
    brain, _, _, _ = _brain(['circle 636 515 37\ndone "The Gmail icon is circled."\n'], step_done=0.9)
    result = asyncio.run(brain.run("Can you show me where the Gmail icon is? Circle it."))
    assert result.status == "done"


def test_the_same_drawing_three_turns_running_is_stuck():
    """Live: circle, say and done, three turns in a row. A drawing changes the
    screen by itself, so that change does not excuse the repeat."""
    script = 'circle 640 332 106 "Engine"\nsay "Here is the engine."\ndone "Drew the engine."\n'
    brain, _, _, _ = _brain(script, max_turns=6)
    ring, push = brain.ring, brain.ring.push
    run = brain.executor.execute

    async def execute(cmd, frame):
        res = await run(cmd, frame)
        push(Frame(b"\xff\xd8ink" + bytes([ring.seq]), 1280, 831, ring.newest().t, display=DISPLAY))
        return res

    brain.executor.execute = execute
    result = asyncio.run(brain.run("draw a simple engine with circles"))
    assert result.status == "stuck" and result.turns == 3
    assert "circle 640 332 106" in result.error


# Variants found in review: each sent again without
# asking.

SEARCH = {"role": "AXTextField", "title": "Search or start new chat", "x": 0, "y": 0, "w": 300, "h": 40}


def test_return_after_a_search_field_return_is_a_send():
    """Click search, type the name, Return, type the message, Return: the
    first Return finds the chat and moves focus to it, so the second one
    sends. A second turn doing the same asks."""
    turn = 'click 100 20\ntype "Sam"\npress return\ntype "{msg}"\npress return\ndone "sent"\n'
    script = [turn.format(msg="hello"), turn.format(msg="hello again")]
    brain, backend, asked, _ = _brain(script, max_turns=2)
    brain._hit = lambda x, y: SEARCH if y < 40 else None
    asyncio.run(brain.run("send Sam a message saying hello"))
    assert [line for line, _ in asked] == ["press return"]
    assert "sends again" in asked[0][1]
    assert _returns(backend) == 3  # the search Returns and the first send, not the second send


def test_a_pixel_click_on_send_without_an_element_table_is_a_send():
    """Drive without a target app has no element table: a click right after
    typing in a chat may be the Send button."""
    turn = 'click 600 780\ntype "{msg}"\nclick 1240 780\ndone "sent"\n'
    script = [turn.format(msg="it works"), turn.format(msg="it works!")]
    brain, backend, asked, _ = _brain(script, max_turns=2)
    brain.notes_app = lambda: "WhatsApp"
    assert brain.table is None
    asyncio.run(brain.run("tell Sam it works"))
    assert [line for line, _ in asked] == ["click 1240 780"]
    assert "sends again" in asked[0][1]


@pytest.mark.parametrize(
    "task",
    [
        "text Sam that it works",
        "let Sam know it works",
        "ask Sam if it works",
        "ping Sam about it",
        "envoyer à Sam que ça marche",
        "dis à Sam que ça marche",
        "enviar a Sam que funciona",
    ],
)
def test_return_after_typing_is_a_send_in_a_chat_task_in_any_app(task):
    """WhatsApp Web, Gmail or Slack in a browser: the app name says nothing,
    but the task is about a message. Return after typing sends."""
    brain, _, asked, _ = _brain(['type "it works"\npress return\n', 'type "it works!"\npress return\n'], max_turns=2)
    brain.frontmost_app = lambda: "Google Chrome"
    asyncio.run(brain.run(task))
    assert len(asked) == 1 and "sends again" in asked[0][1]


def test_a_send_button_is_a_send_in_any_app():
    brain, _, asked, _ = _brain(['type "a"\nclick 100 100\n', 'type "b"\nclick 100 100\n'], max_turns=2)
    send = {"role": "AXButton", "title": "Send", "x": 90, "y": 90, "w": 20, "h": 20}
    brain._hit = lambda x, y: send if (x, y) == (100, 100) else None
    brain.frontmost_app = lambda: "Google Chrome"
    asyncio.run(brain.run("let Sam know it works"))
    assert len(asked) == 1 and "sends again" in asked[0][1]


def test_hold_return_is_a_send():
    script = ['type "hi"\nhold return\nrelease return\n', 'type "hey"\nhold return\nrelease return\n']
    brain, _, asked, _ = _brain(script, max_turns=2)
    asyncio.run(brain.run("reply to Sam"))
    assert [line for line, _ in asked] == ["hold return"]


def test_the_same_send_with_other_case_and_spacing_asks_in_one_turn():
    script = 'type "Hello  Sam"\npress return\ntype "hello sam"\npress return\ndone "sent"\n'
    brain, backend, asked, _ = _brain([script], max_turns=1)
    asyncio.run(brain.run("send hello to Sam"))
    assert len(asked) == 1 and "same message" in asked[0][1]
    assert _returns(backend) == 1


def test_a_routine_handoff_keeps_the_sends():
    """A routine that hands off to the planner: the new brain still knows
    the routine sent, so the planner's send asks."""
    first, backend, _, _ = _brain(['type "hi"\npress return\n'], max_turns=1)
    asyncio.run(first.run("send hi to Sam"))
    brain, _, asked, _ = _brain(['type "hi there"\npress return\n'], max_turns=1)
    brain.carry_sends(first)
    asyncio.run(brain.run("send hi to Sam"))
    assert len(asked) == 1 and "sends again" in asked[0][1]


@pytest.mark.parametrize("task", ["how do I skip the ad", "find the skip button and press it", "tell it to skip"])
def test_how_find_and_tell_do_not_excuse_a_drawing_alone(task):
    brain, _, _, _ = _brain(['box 853 530 77 21 "Skip ad"\ndone "Skipped the ad."\n'], step_done=0.9)
    result = asyncio.run(brain.run(task))
    assert result.status != "done"


def test_a_drawing_with_an_answer_answers_a_question():
    script = 'box 853 530 77 21 "Settings"\nanswer "Settings is the gear at the top right."\ndone "Answered."\n'
    brain, _, _, _ = _brain([script], step_done=0.9)
    result = asyncio.run(brain.run("what does the gear icon open?"))
    assert result.status == "done"


# Found in review.


@pytest.mark.parametrize(
    "app, task, field",
    [
        ("Numbers", "put 42 in B2 and 43 in B3", {"role": "AXTextField", "title": "B2"}),
        ("Terminal", "run ls and then pwd", None),
        ("Visual Studio Code", "add two lines to main.py", {"role": "AXTextArea", "title": "Editor"}),
        ("Google Chrome", "fill in the form: name Sam, city Paris", {"role": "AXTextField", "title": "City"}),
    ],
)
def test_return_after_typing_outside_a_chat_never_asks(app, task, field):
    """Return in Numbers, a terminal, an editor or a form moves on and sends
    nothing: with confirmations off it never asks, and nothing stops."""
    script = ['type "42"\npress return\n', 'type "43"\npress return\n', 'type "44"\npress return\n']
    brain, backend, asked, ks = _brain(script, max_turns=3)
    brain.frontmost_app = lambda: app
    brain._focused = lambda: [field] if field else []
    result = asyncio.run(brain.run(task))
    assert asked == [] and _returns(backend) == 3
    assert result.status != "stopped" and ks.reason is None


@pytest.mark.parametrize("name", ["Add a comment...", "Reply", "Write a message...", "Compose"])
def test_return_in_a_message_field_is_a_send_in_any_app(name):
    """Outside a chat task, a field named for a message still sends on Return."""
    brain, _, asked, _ = _brain(['type "great"\npress return\n', 'type "great!"\npress return\n'], max_turns=2)
    brain.frontmost_app = lambda: "Google Chrome"
    brain._focused = lambda: [{"role": "AXTextArea", "placeholder": name}]
    asyncio.run(brain.run("add great work under the video"))
    assert [line for line, _ in asked] == ["press return"] and "sends again" in asked[0][1]


@pytest.mark.parametrize(
    "task, script",
    [
        ("Hey, can you skip the ad, please?", 'say "Skipping the ad."\nbox 853 530 77 21 "Skip ad"\ndone "Skipped."\n'),
        ("mark all as read", 'box 10 10 80 20 "Mark all as read"\ndone "Marked all as read."\n'),
        ("show hidden files", 'box 10 10 80 20 "Hidden files"\ndone "Hidden files are shown."\n'),
    ],
)
def test_a_drawing_with_words_does_not_do_an_action(task, script):
    brain, _, _, _ = _brain([script], step_done=0.9)
    result = asyncio.run(brain.run(task))
    assert result.status != "done"


def test_show_me_is_done_by_a_drawing():
    brain, _, _, _ = _brain(['box 10 10 80 20 "Settings"\ndone "Boxed Settings."\n'], step_done=0.9)
    assert asyncio.run(brain.run("show me the settings button")).status == "done"


@pytest.mark.parametrize(
    "task",
    ["Answer Sara on LinkedIn", "respond to Sara", "write back to Sara", "message Sara that it works"],
)
def test_answer_and_its_kin_are_send_tasks(task):
    """Live: "Answer Sara on LinkedIn" in Chrome clicked Send three times
    with no ask (no element table: each click is unknown)."""
    turn = 'click 600 780\ntype "{msg}"\nclick 1240 780\ndone "sent"\n'
    script = [turn.format(msg=m) for m in ("Thanks Sara", "Thanks Sara!", "Thanks, Sara")]
    brain, _, asked, _ = _brain(script, answers=[True, True], max_turns=3)
    brain.frontmost_app = lambda: "Google Chrome"
    asyncio.run(brain.run(task))
    assert [line for line, _ in asked] == ["click 1240 780", "click 1240 780"]


def test_an_unnamed_icon_after_typing_in_a_chat_is_a_send():
    turn = 'type "{msg}"\nclick 100 100\n'
    brain, _, asked, _ = _brain([turn.format(msg="a"), turn.format(msg="b")], max_turns=2)
    brain._hit = lambda x, y: {"role": "AXButton", "x": 90, "y": 90, "w": 20, "h": 20}
    brain.frontmost_app = lambda: "Google Chrome"
    asyncio.run(brain.run("answer Sara on LinkedIn"))
    assert [line for line, _ in asked] == ["click 100 100"]


def test_a_composer_named_for_its_channel_is_not_a_search_field():
    """Live: Slack's "Message #job-search" sent three times with no ask."""
    composer = {"role": "AXTextArea", "title": "Message #job-search"}
    assert not is_search_field(composer)
    assert not is_search_field({"role": "AXTextArea", "placeholder": "Reply to the filter thread"})
    assert is_search_field({"role": "AXTextField", "placeholder": "Search messages"})
    script = [f'type "{m}"\npress return\n' for m in ("hi", "hi!", "hi there")]
    brain, backend, asked, _ = _brain(script, answers=[True, True], max_turns=3)
    brain.frontmost_app = lambda: "Slack"
    brain._focused = lambda: [composer]
    asyncio.run(brain.run("say hi in job-search"))
    assert [line for line, _ in asked] == ["press return", "press return"]
    assert _returns(backend) == 3


def test_return_enter_a_typed_line_break_and_cmd_return_are_one_send():
    """In one turn, the same text sent with press return, press enter, a
    typed line break and cmd+return is the same send each time."""
    script = 'type "hello"\npress return\ntype "hello\\n"\ntype "hello"\npress enter\ntype "hello"\npress cmd+return\n'
    brain, _, asked, _ = _brain([script], answers=[True, True, True], max_turns=1)
    brain.frontmost_app = lambda: "WhatsApp"
    asyncio.run(brain.run("send hello to Sam"))
    assert [line for line, _ in asked] == ['type "hello\\n"', "press enter", "press cmd+return"]
    assert all("same message" in why for _, why in asked)


# Lead review of b6cba4271: a correct drawing then done was refused for show
# tasks worded in French, Spanish or German, or with find, which, box, mark,
# point at or outline.

BOX_DONE = 'box 10 10 80 20 "Gmail"\ndone "Boxed it."\n'


@pytest.mark.parametrize(
    "task",
    [
        "où est l'icône Gmail ?",
        "¿dónde está el botón de exportar?",
        "wo ist das Gmail-Symbol?",
        "help me find the export button",
        "which icon is Gmail?",
        "box the settings button",
        "please box it",
        "point at the export button",
        "outline the chart",
        "mark the Save button",
        "montre-moi le bouton Exporter",
        "muéstrame el botón de exportar",
        "zeig mir den Export-Knopf",
        "trouve le bouton Exporter",
        "encuentra el botón de exportar",
        "finde den Export-Knopf",
        "quelle icône est Gmail ?",
        "¿cuál es el icono de Gmail?",
        "welches Symbol ist Gmail?",
    ],
)
def test_a_drawing_then_done_does_a_show_task(task):
    brain, _, _, _ = _brain([BOX_DONE], step_done=0.9)
    result = asyncio.run(brain.run(task))
    assert result.status == "done" and result.turns == 1


@pytest.mark.parametrize(
    "task",
    [
        "trouve le bouton Passer et clique dessus",
        "encuentra el botón y pulsa en él",
        "finde den Knopf und klicke ihn",
        "which button skips the ad? press it",
        "marca todo como leído",
        "mark it as done",
        "check the box next to Remember me",
    ],
)
def test_find_or_mark_with_an_action_is_not_done_by_a_drawing(task):
    brain, _, _, _ = _brain([BOX_DONE], step_done=0.9)
    result = asyncio.run(brain.run(task))
    assert result.status != "done"


def test_the_refusal_says_to_answer_when_the_task_only_asked_to_show():
    brain, _, _, _ = _brain([BOX_DONE, 'answer "The export button is boxed."\ndone "Showed it."\n'], step_done=0.9)
    result = asyncio.run(brain.run("the export button, please"))
    feedback = brain.provider.calls[1]["messages"][1].content
    assert "If the task only asked to show it, say so with answer and done" in feedback
    assert "do it with click, type or press" in feedback
    # The model said so with answer and done: the drawing is the reply.
    assert result.status == "done" and result.turns == 2


def test_say_after_the_refusal_does_not_turn_a_drawing_into_an_action():
    """Only answer, after a refusal, says the task asked to be shown: saying
    "Skipping the ad." still skips nothing."""
    script = [BOX_DONE, 'say "Skipping the ad."\ndone "Skipped."\n']
    brain, _, _, _ = _brain(script, step_done=0.9, max_turns=2)
    result = asyncio.run(brain.run("Hey, can you skip the ad, please?"))
    assert result.status != "done"


# Space or Return on a focused Send button presses it like a click does. With
# a click it was a send in any app; pressed from the keyboard it went out a
# second time unasked with confirmations off.
@pytest.mark.parametrize("line", ["press space", "press return", "hold space", 'type " "', "press shift+space"])
@pytest.mark.parametrize("name", ["Send", "Submit", "Post", "Reply"])
def test_space_or_return_on_a_focused_send_button_is_a_send(line, name):
    extra = "\nrelease space" if line == "hold space" else ""
    brain, _, asked, _ = _brain([f"{line}{extra}\n", f"{line}{extra}\n"], max_turns=2)
    brain.frontmost_app = lambda: "Google Chrome"
    brain._focused = lambda: [{"role": "AXButton", "title": name}]
    asyncio.run(brain.run("finish the feedback form"))
    assert [a for a, _ in asked] == [line] and "sends again" in asked[0][1], asked


def test_space_in_a_field_named_for_sending_is_not_a_send():
    # Typing a space into a field whose name says Send ("Send a message") types
    # a space: the field is not a button.
    script = ['type "hi there"\n', 'type "and more"\n']
    brain, _, asked, _ = _brain(script, max_turns=2)
    brain.frontmost_app = lambda: "Google Chrome"
    brain._focused = lambda: [{"role": "AXTextField", "placeholder": "Send a message"}]
    asyncio.run(brain.run("finish the feedback form"))
    assert asked == []


# Verdict.force also marks credentials, signatures and payments,
# which ask with confirmations off. Only a resend says "not sent again".
def test_a_refused_payment_is_not_called_a_second_send():
    brain, _, asked, ks = _brain(["click 100 100\n"], max_turns=1)
    pay = {"role": "AXButton", "title": "Pay now", "x": 90, "y": 90, "w": 20, "h": 20}
    brain._hit = lambda x, y: pay if (x, y) == (100, 100) else None
    asyncio.run(brain.run("pay the invoice"))
    assert len(asked) == 1 and asked[0][1].startswith("always asks: payment"), asked
    assert "not sent again" not in (ks.reason or "") and "denied" in (ks.reason or ""), ks.reason
    assert not any("would send again" in f for f in brain.feedback)


def test_a_payment_that_sends_again_keeps_the_payment_reason_first():
    """Send $20 is a send and a payment. The second one asks with both
    reasons, the payment first; a no stops it as a second send."""
    brain, _, asked, ks = _brain(["click 100 100\n", "click 100 100\n"], answers=[True, False], max_turns=2)
    send = {"role": "AXButton", "title": "Send $20", "x": 90, "y": 90, "w": 20, "h": 20}
    brain._hit = lambda x, y: send if (x, y) == (100, 100) else None
    asyncio.run(brain.run("send Sam twenty dollars"))
    assert len(asked) == 2 and asked[0][1].startswith("always asks: payment"), asked
    assert asked[1][1].startswith("always asks: payment") and "sends again" in asked[1][1], asked
    assert "not sent again" in (ks.reason or ""), ks.reason
