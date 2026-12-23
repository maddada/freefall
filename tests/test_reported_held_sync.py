"""The client's held report (client.state `held`) seeds the brain's held state.

Public #2582: a drawing run on 0.3.0 failed with KeyError: 'mouse_left'. The
Mac client reports a held mouse button as `mouse_<button>`, and the Windows
and Linux clients name modifiers ctrl, alt and win. The brain copied those
names into HeldState.keys as they came, and letting go (a stop, a failed line,
the end of a run) looked each one up in KEY_CODES. No real model, no input.
"""

import pytest

from brain_host import as_brain_host

from freefall.act.events import HeldState, release_all, sync_held
from freefall.config import Config
from freefall.server.session import Session


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    as_brain_host(monkeypatch, "macos")


def test_a_reported_mouse_button_is_the_held_button_not_a_key():
    held = HeldState()
    sync_held(held, ["mouse_left", "cmd"])
    assert held.button == "left" and held.keys == ["cmd"]
    kinds = [(e.kind, e.key or e.button) for e in release_all(held)]
    assert kinds == [("mouse_up", "left"), ("key_up", "cmd")]


def test_client_key_names_are_read_as_the_brain_names_them():
    held = HeldState()
    sync_held(held, ["ctrl", "alt", "win", "rightctrl", "Shift", "mouse_right", "ctrl"])
    assert held.keys == ["control", "option", "cmd", "rightcontrol", "shift"]
    assert held.button == "right"


def test_a_name_the_brain_does_not_know_never_breaks_letting_go():
    held = HeldState()
    sync_held(held, ["fn_lock_9", "cmd"])
    assert held.keys == ["cmd"]
    held.keys.append("not_a_key")  # however it got there, a stop still lets go
    assert [e.key for e in release_all(held)] == ["cmd"] and held.keys == []


def test_a_run_started_while_the_client_holds_the_mouse_lets_go_cleanly():
    s = Session(Config(provider="fake:demo", decider="fake"))
    try:
        s.platform = "macos"
        s.state["held"] = ["mouse_left", "shift"]
        brain = s.brain()
        sink = brain.executor
        assert sink.held.button == "left" and sink.held.keys == ["shift"]
        sink.release_all()  # was KeyError: 'mouse_left'
        assert sink.held.button is None and sink.held.keys == []
    finally:
        s.tasks.close()
