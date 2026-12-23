"""freefall run on macOS leaves password managers out of its ScreenCaptureKit frames.

No screen is captured here: a stand-in module takes ScreenCaptureKit's place,
and the test checks which apps the backend's filter excludes.
"""

import re
import sys
import types
from pathlib import Path

from freefall.capture import backends

SWIFT_LIST = Path(__file__).resolve().parents[1] / "app/Sources/FreefallCore/PasswordManagers.swift"


def test_password_managers_are_always_excluded(monkeypatch):
    monkeypatch.setitem(sys.modules, "ScreenCaptureKit", types.ModuleType("ScreenCaptureKit"))
    for asked in (None, [], ["com.example.notes"]):
        b = backends.SCKBackend(asked)
        assert backends.PASSWORD_MANAGER_BUNDLE_IDS <= b.exclude
        assert set(asked or []) <= b.exclude


def test_the_list_is_the_mac_apps_list():
    # The Mac app blacks out the same apps (PasswordManagers.bundleIDs).
    text = SWIFT_LIST.read_text(encoding="utf-8")
    block = text[text.index("bundleIDs: Set<String> = [") : text.index("]", text.index("bundleIDs: Set<String> = ["))]
    assert set(re.findall(r'"([^"]+)"', block)) == set(backends.PASSWORD_MANAGER_BUNDLE_IDS)
