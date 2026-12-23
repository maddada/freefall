"""Public #2487: FREEFALL_PROVIDER=gemini (a vendor with no model) starts the
brain as if all were well, and then every request ends in
`bad_event: Invalid event or busy session` and a client timeout.

The spec is still refused (a model is never picked behind the user's back),
but the brain says why at start, and each request gets error `bad_config`
with the same words, before any task exists."""

import asyncio
import json

from test_firstrun import _clear_keys, _send, _session

from freefall.cli import serve_notes
from freefall.config import Config
from freefall.providers import spec_problem


async def _next_error(ws):
    async with asyncio.timeout(5):
        while True:
            ev = json.loads(await ws.recv())
            assert ev["type"] != "task.updated", ev  # refused before any task exists
            if ev["type"] == "error":
                return ev["data"]


def test_a_vendor_without_a_model_is_named_as_the_problem():
    assert "needs a model, e.g. gemini:<model>" in spec_problem("gemini")
    assert "unknown provider vendor" in spec_problem("nonsense")
    assert spec_problem("gemini:gemini-3.1-flash-lite") is None
    assert spec_problem("chatgpt:") is None and spec_problem("fake:demo") is None


def test_a_typed_request_on_a_bare_vendor_says_what_to_fix(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-not-a-key")

    async def run():
        async with _session(Config(provider="gemini", decider="local"), "dry-run") as (ws, s):
            await _send(ws, "input.text.append", text="Describe what is on my screen")
            err = await _next_error(ws)
            assert err["code"] == "bad_config", err
            assert "needs a model, e.g. gemini:<model>" in err["message"]
            assert s.job is None and s.tasks.list() == []

    asyncio.run(run())


def test_the_brain_says_so_when_it_starts(monkeypatch):
    _clear_keys(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-not-a-key")
    notes = serve_notes(Config(provider="gemini", decider="local", stt="off"))
    assert any("needs a model, e.g. gemini:<model>" in n and "every request will fail" in n for n in notes), notes
