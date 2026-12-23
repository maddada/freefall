"""The repeat guard and a retype that changes the screen (public #1313, item 4 of #1260).

A field that appends shows new text after every identical `type`, so a
changed screen is no sign of progress for a turn that types: the same typing
turn three times running stops as stuck, a done written for a retype is not
believed, and the user is told why the run stopped. Scrolls and Next clicks
that keep changing the screen stay exempt.

Ported from Theskr142's public #1313 onto #251's repeat guard.
"""

import asyncio

import pytest

from freefall.brain.loop import RunResult
from freefall.decide.fake import FakeDecider
from freefall.server.session import failure_message
from test_brain import _clicks, _live, _screen_moves_after_each_action

# The local decider's step_done has no opinion: a fixed 0.5.
NO_OPINION = FakeDecider({"risk": 0})
RETYPE_REASON = "the same text was typed in 2 turns in a row"


def _typed(backend):
    return [e.text for e in backend.posted if e.kind == "unicode"]


@pytest.mark.parametrize("line", ['type "hello"', 'write "hello"', 'type"hello"'])
def test_retyping_into_a_field_that_appends_stops_as_stuck(line):
    brain, provider, backend, _ = _live(line + "\n", decider=NO_OPINION, max_turns=6)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("write hello in the note"))
    assert result.status == "stuck" and result.turns == 3 and len(provider.calls) == 3
    assert _typed(backend) == ["hello", "hello"]  # the third copy never ran
    assert "exactly the same actions" in provider.calls[2]["messages"][1].content


def test_a_typing_turn_with_other_lines_is_still_a_typing_turn():
    brain, provider, backend, _ = _live('click 400 300\ntype "hello"\n', decider=NO_OPINION, max_turns=6)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("write hello in the note"))
    assert result.status == "stuck" and result.turns == 3
    assert _typed(backend) == ["hello", "hello"]


@pytest.mark.parametrize(
    "turn",
    ['type "N/A"\npress tab\n', 'type "N/A"\npress shift+tab\n', 'type "N/A\\t"\n'],
)
def test_the_same_value_then_tab_on_a_changing_screen_keeps_running(turn):
    """Found in review: a form that takes N/A in field after field.
    Tab moves to the next field, so the same text goes into a new field each
    turn, as a Return-submitted installer answer does. Main finished; the
    retype rule stopped it as stuck at turn 3."""
    brain, provider, backend, _ = _live(turn, decider=NO_OPINION, max_turns=5)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("fill N/A into every empty field"))
    assert result.status == "max_turns" and result.turns == 5, result
    assert [t.rstrip("\t") for t in _typed(backend)] == ["N/A"] * 5 and result.stuck_reason == ""


def test_the_same_value_then_tab_with_no_screen_change_is_stuck_as_before():
    brain, provider, backend, _ = _live('type "N/A"\npress tab\n', decider=NO_OPINION, max_turns=5)
    result = asyncio.run(brain.run("fill N/A into every empty field"))
    assert result.status == "stuck" and result.turns == 3


def test_retyping_with_no_screen_change_is_stuck_as_before():
    brain, provider, backend, _ = _live('type "hello"\n', decider=NO_OPINION, max_turns=6)
    result = asyncio.run(brain.run("write hello in the note"))
    assert result.status == "stuck" and result.turns == 3
    assert _typed(backend) == ["hello", "hello"]


@pytest.mark.parametrize("line", ["scroll 640 400 0 500", "click 900 700"])
def test_scrolls_and_next_clicks_that_change_the_screen_keep_running(line):
    brain, provider, backend, _ = _live(line + "\n", decider=NO_OPINION, max_turns=5)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("finish the setup wizard"))
    assert result.status == "max_turns" and result.turns == 5 and len(provider.calls) == 5
    assert _typed(backend) == [] and result.stuck_reason == ""
    if line.startswith("click"):
        assert _clicks(backend) == 5


class ReadsTheScreen(FakeDecider):
    """step_done says done once a frame shows the typed text."""

    async def decide(self, questions, *, text="", images=(), state=None):
        shown = any(f.jpeg.startswith(b"\xff\xd8moved") for f in images)
        self.answers = {"risk": 0, "step_done": 0.95 if shown else 0.1}
        return await super().decide(questions, text=text, images=images, state=state)


def test_a_decider_that_reads_the_screen_ends_the_run_after_one_type():
    brain, provider, backend, _ = _live('type "hello"\n', decider=ReadsTheScreen(), max_turns=6)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("write hello in the note"))
    assert result.status == "done" and result.turns == 1
    assert _typed(backend) == ["hello"]
    assert "verified complete by step_done" in result.summary


# Condition 1: typing the same text again earns no done credit.


def test_done_after_typing_the_same_text_again_is_not_believed():
    """The verifier would pass (the field shows the text), but the second turn
    typed exactly what the first did: its done is refused, and the third copy
    is skipped as stuck."""
    brain, provider, backend, _ = _live(
        ['type "hello"\n', 'type "hello"\ndone "typed hello"\n', 'type "hello"\ndone "typed hello"\n'],
        decider=FakeDecider({"risk": 0, "step_done": 0.95}),
        early_done_threshold=None,
        max_turns=6,
    )
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("write hello in the note"))
    assert result.status == "stuck" and result.turns == 3
    assert _typed(backend) == ["hello", "hello"]
    feedback = provider.calls[2]["messages"][1].content
    assert "done after typing exactly the same text" in feedback
    assert RETYPE_REASON in result.stuck_reason


def test_a_first_type_with_done_is_still_believed():
    brain, _, backend, _ = _live(
        'type "hello"\ndone "typed hello"\n',
        decider=FakeDecider({"risk": 0, "step_done": 0.95}),
        early_done_threshold=None,
    )
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("write hello in the note"))
    assert result.status == "done" and result.turns == 1 and _typed(backend) == ["hello"]


def test_no_early_done_after_a_retype():
    """step_done says done only after the second copy (the field shows it
    twice): no early done credit for a retype; the run stops as stuck."""

    class DoneAfterTwo(FakeDecider):
        async def decide(self, questions, *, text="", images=(), state=None):
            self.answers = {"risk": 0, "step_done": 0.95 if len(_typed(backend)) >= 2 else 0.1}
            return await super().decide(questions, text=text, images=images, state=state)

    brain, provider, backend, _ = _live('type "hello"\n', decider=DoneAfterTwo(), max_turns=6)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("write hello in the note"))
    assert result.status == "stuck" and _typed(backend) == ["hello", "hello"]


def test_done_alone_after_a_retype_is_checked_as_usual():
    """The model was told to check the field: a done with no new typing is
    verified the normal way."""
    brain, _, backend, _ = _live(
        ['type "hello"\n', 'type "hello"\ndone "typed"\n', 'done "the note says hello"\n'],
        decider=FakeDecider({"risk": 0, "step_done": 0.95}),
        early_done_threshold=None,
    )
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("write hello in the note"))
    assert result.status == "done" and result.turns == 3 and _typed(backend) == ["hello", "hello"]


def test_retype_done_on_the_last_turn_is_unverified_not_done():
    brain, _, backend, _ = _live(
        ['type "hello"\n', 'type "hello"\ndone "typed"\n'],
        decider=FakeDecider({"risk": 0, "step_done": 0.95}),
        early_done_threshold=None,
        max_turns=2,
    )
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("write hello in the note"))
    assert result.status == "unverified" and "typing the same text again" in result.error


# Condition 2: the user is told why the guard stopped.


def test_the_user_sees_why_a_retype_stopped():
    brain, _, _, _ = _live('type "secret words"\n', decider=NO_OPINION, max_turns=6)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("write in the note"))
    assert result.status == "stuck"
    message = failure_message(result)
    assert message.startswith("Stopped: " + RETYPE_REASON) and "not typed a third time" in message
    assert "secret words" not in message  # the typed text is never echoed


def test_a_click_repeat_keeps_the_plain_stuck_message():
    brain, _, _, _ = _live("click 746 519\n")
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "stuck" and result.stuck_reason == ""
    assert failure_message(result) == "Stopped: the same actions kept repeating without progress"


def test_failure_message_without_a_reason_is_unchanged():
    assert failure_message(RunResult("stuck", error="x")) == "Stopped: the same actions kept repeating without progress"


def test_an_installer_answered_with_y_and_return_three_times_is_progress():
    """Lead review of b6cba4271: an installer asks three times; `type "y"` and
    Return each time is the same turn, but Return submits the text, so nothing
    is appended and the moving screen is progress, not a retype."""
    turn = 'type "y"\npress return\n'
    brain, provider, backend, _ = _live(
        [turn, turn, turn, 'done "installed"\n'],
        decider=FakeDecider({"risk": 0, "step_done": 0.95}),
        early_done_threshold=None,
    )
    brain.frontmost_app = lambda: "Terminal"
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("run the installer and accept every prompt"))
    assert result.status == "done" and result.turns == 4
    assert _typed(backend) == ["y", "y", "y"]
    assert sum(e.kind == "key_down" and e.key == "return" for e in backend.posted) == 3


def test_a_typed_line_break_also_submits():
    turn = 'type "y\\n"\n'
    brain, _, backend, _ = _live(
        [turn, turn, turn, 'done "installed"\n'],
        decider=FakeDecider({"risk": 0, "step_done": 0.95}),
        early_done_threshold=None,
    )
    brain.frontmost_app = lambda: "Terminal"
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("run the installer and accept every prompt"))
    assert result.status == "done" and result.turns == 4


def test_y_and_return_with_no_screen_change_is_still_stuck():
    turn = 'type "y"\npress return\n'
    brain, _, backend, _ = _live(turn, decider=NO_OPINION)
    brain.frontmost_app = lambda: "Terminal"
    result = asyncio.run(brain.run("run the installer and accept every prompt"))
    assert result.status == "stuck" and result.turns == 3
