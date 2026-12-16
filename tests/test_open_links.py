"""Link commands use the normal gate. No browser, mail app or provider is run."""

import asyncio

import pytest

from freefall import instant
from freefall.commands import Command, Rejected, parse_line, quote
from freefall.safety.gate import SafetyGate
from test_brain import make
from test_instant import ack, client, send, until
from brain_host import as_brain_host


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    # The gates in this file name macOS: the brain reads key names like a Mac
    # on every runner (tests/conftest.py).
    as_brain_host(monkeypatch, "macos")


@pytest.mark.parametrize(
    "request_text, address",
    [
        ("open example.com", "https://example.com"),
        ("Open github.com/trending", "https://github.com/trending"),
        ('please open "example.com/path?q=one&sort=two#top"', "https://example.com/path?q=one&sort=two#top"),
        ("open http://example.org:8080/a", "http://example.org:8080/a"),
        ("open https://example.org/a!", "https://example.org/a!"),
        ("open HTTPS://example.org", "HTTPS://example.org"),
        ("open example.org:8443/path", "https://example.org:8443/path"),
        (
            "open mailto:me@example.org?subject=Hi%20there&body=Hello",
            "mailto:me@example.org?subject=Hi%20there&body=Hello",
        ),
    ],
)
def test_instant_link_is_one_gated_command(request_text, address):
    lines = instant.plan(instant.match(request_text), 640, 400)
    assert lines == ["open " + quote(address)]
    command = parse_line(lines[0])
    assert isinstance(command, Command) and command.args["text"] == address
    assert SafetyGate(platform="macos").needs_risk_check(command)


@pytest.mark.parametrize("address", ["file:///tmp/test", "ftp://example.org", "custom:abc", "data:text/plain,hello"])
def test_unknown_scheme_never_falls_back_to_a_planner(address):
    cmd = parse_line("open " + quote(address))
    assert isinstance(cmd, Rejected) and "open_scheme_refused" in cmd.reason
    with pytest.raises(instant.InstantError, match="open_scheme_refused"):
        instant.plan(instant.match("open " + address), 640, 400)


@pytest.mark.parametrize(
    "address",
    [
        "https:///missing",
        "http://user@example.org",
        "https://example.org:99999",
        "https://example.org/%00",
        "https://example.org/%zz",
        "https://example.org/a b",
        "mailto://other@example.org",
        "mailto:a@example.org?attach=example",
        "mailto:a@example.org?subject=test%0D%0Aheader",
        "mailto:missing",
    ],
)
def test_malformed_link_is_rejected(address):
    assert isinstance(parse_line("open " + quote(address)), Rejected)


def test_app_folder_and_longer_tasks_keep_their_meaning():
    for name in ["Safari.app", "com.apple.Safari", "README.md", "Downloads", "~/example.com", "/tmp/example.org"]:
        assert instant.match("open " + name).text == name
    assert instant.match("open example.com and find the docs") is None


def test_url_is_not_compared_to_the_frontmost_app_name():
    brain, _, backend, _ = make('open "https://example.org"\ndone "opened"\n', dry_run=False, verify_done=False)
    brain.frontmost_app = lambda: "Safari"
    result = asyncio.run(brain.run("show the site"))
    assert result.timings[0].command == 'open "https://example.org"'
    assert result.timings[0].extra["verdict"] == "allow"
    assert brain._app_check() is None
    assert not backend.posted


def test_wire_opens_without_planner_and_refuses_unknown_scheme():
    async def run():
        async with client("dry-run", decider="local") as (ws, session):
            await send(ws, "input.text.append", text="open example.com")
            command = (await until(ws, "computer.commands"))["cmds"][0]
            assert command["line"] == 'open "https://example.com"' and command["mode"] == "dry-run"
            await ack(ws, command)
            await asyncio.wait_for(session.job, 2)
            await send(ws, "input.text.append", text="open custom:unknown")
            assert "open_scheme_refused" in (await until(ws, "error", code="instant"))["message"]
            await asyncio.wait_for(session.job, 2)

    asyncio.run(asyncio.wait_for(run(), 6))
