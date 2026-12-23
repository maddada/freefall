"""A test that hangs stops the run with every thread's traceback.

A test that runs over TIMEOUT_S seconds ends pytest at once (faulthandler,
exit code 1) and prints where each thread was, so a hang fails its CI job in
minutes instead of at the job's 30 minute limit, and the log names the test.
faulthandler's watchdog is its own C thread: it fires even when the test
holds the GIL (a regex that backtracks) or waits in a system call (a socket
accept). A test that needs longer says so with @pytest.mark.timeout_s(N).
tests/conftest.py loads this; FREEFALL_TEST_TIMEOUT_S changes the default
(0 turns it off, for a debugger).
"""

from __future__ import annotations

import faulthandler
import os
import sys

import pytest

TIMEOUT_S = 120.0

_stderr_fd: int | None = None


def timeout_s(item: pytest.Item) -> float:
    marker = item.get_closest_marker("timeout_s")
    if marker is not None:
        return float(marker.args[0])
    return float(os.environ.get("FREEFALL_TEST_TIMEOUT_S", TIMEOUT_S))


def pytest_configure(config: pytest.Config) -> None:
    global _stderr_fd
    config.addinivalue_line("markers", "timeout_s(seconds): this test may run up to `seconds` (tests/hang_guard.py)")
    # Output capture is off while plugins configure, so this is the real
    # stderr; during a test, file descriptor 2 goes to the capture file.
    _stderr_fd = os.dup(sys.stderr.fileno())


def pytest_unconfigure(config: pytest.Config) -> None:
    global _stderr_fd
    faulthandler.cancel_dump_traceback_later()
    if _stderr_fd is not None:
        os.close(_stderr_fd)
        _stderr_fd = None


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None):
    seconds = timeout_s(item)
    if seconds <= 0 or _stderr_fd is None:
        return (yield)
    faulthandler.dump_traceback_later(seconds, exit=True, file=_stderr_fd)
    try:
        return (yield)
    finally:
        faulthandler.cancel_dump_traceback_later()


@pytest.hookimpl(tryfirst=True)
def pytest_enter_pdb() -> None:
    faulthandler.cancel_dump_traceback_later()
