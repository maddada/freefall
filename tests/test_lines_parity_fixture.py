"""The Rust line parser's parity fixture still says what this Python parser does.

clients/brain/lines/tests/fixtures/lines_cases.json holds the Python
parser's results for every line and streamed session of the test suite and
more; the Rust parser (clients/brain/lines/tests/parity.rs) must give the
same ones. This test runs each case through Python again, so a change to the
grammar fails here until the fixture is regenerated (dev repo: `make
parity-fixtures`) and the Rust parser follows. The code point sweeps depend
on the Unicode tables, so each code point is checked when this Python gives
it the category the fixture's Python (3.13, the brain the DMG ships) did.
"""

from __future__ import annotations

import json
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path

from brain_host import as_brain_host

from freefall import commands as c
from freefall import draw
from freefall.act import keys
from freefall.elements import ElementTable

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "clients/brain/lines/tests/fixtures/lines_cases.json"
SENTINEL = "⟦c⟧"
REPR_SENTINEL = "⟦r⟧"
ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-_"


@lru_cache(maxsize=1)
def fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def elements_of(e):
    if e is None:
        return None
    items = {int(k): v for k, v in e["items"].items()}
    return items if e["table"] is None else ElementTable(e["table"], 0, 0, 0, items)


def table(i):
    return None if i is None else fixture()["tables"][i]


def out(p, e):
    if p is None:
        return None
    if isinstance(p, c.Command):
        o = {"verb": p.verb, "args": p.args, "raw": p.raw, "index": p.index, "source": p.source}
    else:
        o = {"rejected": True, "raw": p.raw, "reason": p.reason, "index": p.index}
    o = json.loads(json.dumps(o, ensure_ascii=False))
    a = o.get("args")
    if isinstance(a, dict) and "element" in a:
        assert a["element"] == e["items"][str(a["el"])] and a["table"] == e["table"]
        o["args"] = {**a, "element": "<el>", "table": "<table>"}
    return o


def host(monkeypatch, windows: bool) -> None:
    as_brain_host(monkeypatch, "windows" if windows else "macos")


def test_every_line_parses_the_same(monkeypatch):
    bad = []
    for case in sorted(fixture()["lines"], key=lambda x: x["k"]):
        host(monkeypatch, case["k"])
        e = table(case["e"])
        p = c.parse_line(case["l"], width=case["w"], height=case["h"], index=case["i"], elements=elements_of(e))
        if out(p, e) != case["o"]:
            bad.append(case["l"])
    assert not bad, f"{len(bad)} lines changed; regenerate the fixture: {bad[:5]}"
    assert len(fixture()["lines"]) > 5_000


def test_every_session_streams_the_same(monkeypatch):
    bad = []
    for s in fixture()["sessions"]:
        host(monkeypatch, s["k"])
        e = table(s["e"])
        p = c.LineParser(width=s["w"], height=s["h"], space=s["space"], elements=elements_of(e))
        got = [[out(x, e) for x in (p.feed(op[1]) if op[0] == "feed" else p.flush())] for op in s["ops"]]
        if got != s["results"] or p.prose != s["prose"] or p.count != s["count"]:
            bad.append(s["ops"])
    assert not bad, f"{len(bad)} sessions changed; regenerate the fixture: {bad[:3]}"


def test_key_names_are_the_same(monkeypatch):
    bad = []
    for kind, s, mac, win in fixture()["keys"]:
        for windows, want in ((False, mac), (True, win)):
            host(monkeypatch, windows)
            got = keys.normalize_key(s) if kind == "key" else keys.parse_combo(s)
            if got != want:
                bad.append((kind, s, windows))
    assert not bad, bad[:5]


def test_texts_are_the_same():
    for t in fixture()["texts"]:
        assert int(draw.asks_for_secret(t[0])) == t[1], t[0]
        assert draw.strip_links(t[0]) == (t[2] if len(t) > 2 else t[0]), t[0]


def _normalize(v, ch):
    if isinstance(v, str):
        esc = repr(ch)[1:-1]
        if esc != ch and ch not in esc:
            v = v.replace(esc, REPR_SENTINEL)
        return v.replace(ch, SENTINEL)
    if isinstance(v, list):
        return [_normalize(x, ch) for x in v]
    if isinstance(v, dict):
        return {k: _normalize(x, ch) for k, x in v.items()}
    return v


SAMPLE = {
    "table": "t1",
    "items": {
        "1": {"n": 1, "role": "AXTextField", "title": "Search", "x": 10, "y": 10, "w": 200, "h": 20},
        "2": {"n": 2, "role": "AXButton", "title": "Send", "x": 220, "y": 10, "w": 40, "h": 20},
        "3": {"n": 3, "role": "AXButton", "title": "Archive", "enabled": False, "x": 10, "y": 40, "w": 40, "h": 20},
        "4": {"n": 4, "role": "AXButton", "help": "Move to Trash", "x": 60, "y": 40, "w": 20, "h": 20},
        "5": {"n": 5, "role": "AXGroup", "x": 0, "y": 0, "w": 400, "h": 300},
    },
}


def _link_template(template: str) -> bool:
    return template.startswith('open "') and ("://" in template or "mailto:" in template)


def test_code_point_sweeps_are_unchanged(monkeypatch):
    host(monkeypatch, False)
    f = fixture()
    cps = [cp for a, b in f["domain"] for cp in range(a, b + 1)]
    cats = [f["categories"][2 * i : 2 * i + 2] for i in range(len(cps))]
    # Compare only the code points this Python reads as the fixture's did.
    checked = [(i, cp) for i, cp in enumerate(cps) if unicodedata.category(chr(cp)) == cats[i]]
    assert len(checked) > 0.95 * len(cps), "this Python reads too many code points differently"
    assert len(f["sweeps"]) >= 34
    t = elements_of(SAMPLE)
    for s in f["sweeps"]:
        w = s["width"]
        # urllib.parse changed within 3.13 (open links): only the generator's
        # Python reads the link templates as the fixture does.
        if _link_template(s["template"]) and sys.version_info < (3, 13, 15):
            continue
        for i, cp in checked:
            idx = 0
            for d in s["code"][i * w : (i + 1) * w]:
                idx = idx * 64 + ALPHABET.index(d)
            p = c.parse_line(s["template"].replace("{}", chr(cp)), width=1280, height=800, elements=t)
            got = json.dumps(_normalize(out(p, SAMPLE), chr(cp)), ensure_ascii=False, sort_keys=True)
            assert got == s["outs"][idx], (s["template"], hex(cp))
