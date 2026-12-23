"""Socket pairs that leave no TIME_WAIT, for the Windows test run.

Windows has no Unix socket pair, so Python builds socket.socketpair from two
loopback TCP sockets, and every asyncio event loop makes one for its wake-up
channel. A closed TCP pair keeps its ports in TIME_WAIT for up to four
minutes. The suite starts thousands of event loops (each asyncio.run makes
one), so a run can use up the loopback ports. The pair's connect is
non-blocking, so when it fails the accept() after it has no timeout and waits
forever: the Windows job hung in tests/test_gate_always_ask.py until its
30 minute limit. tests/conftest.py installs `socketpair` below on Windows:
each pair closes with a reset (SO_LINGER on, 0 seconds), which leaves no
TIME_WAIT. A wake-up channel holds nothing that matters once it closes.
"""

from __future__ import annotations

import socket
import struct
import sys

# struct linger: two unsigned shorts on Windows, two ints elsewhere.
RESET_ON_CLOSE = struct.pack("HH" if sys.platform == "win32" else "ii", 1, 0)

_original = socket.socketpair


def reset_on_close(pair: tuple[socket.socket, socket.socket]) -> tuple[socket.socket, socket.socket]:
    """Make both ends of a TCP pair close with a reset. A Unix pair has no
    TIME_WAIT and is returned as it is."""
    for end in pair:
        if end.family in (socket.AF_INET, socket.AF_INET6):
            end.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, RESET_ON_CLOSE)
    return pair


def socketpair(*args, **kwargs) -> tuple[socket.socket, socket.socket]:
    return reset_on_close(_original(*args, **kwargs))


def install() -> None:
    """asyncio looks up socket.socketpair each time it builds a loop."""
    socket.socketpair = socketpair
