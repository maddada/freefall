"""Typed text never reaches a file or a log: only its length and a kind.

The brain types values for the running task (a search, a reply, a password
after the user said yes, a card number) and keeps them in memory while it
needs them. Every log goes through `scrub` first: the run logs
(runs/*.jsonl), task notes written to tasks.sqlite, and the brain's console
output, which the app keeps as brain.log. Task titles are the user's own
requests and are never scrubbed: a task is re-run from its title. `scrub`
replaces

1. the text of every type line in a string, quoted (`type "..."`,
   `type #N "..."`, `write "..."`) anywhere, unquoted (`type x`,
   `type: x`) where a command line stands, also a line that was refused, and
2. every value this brain typed or was asked to type (the parser and the
   instant commands call `remember`), wherever it appears: a done summary,
   an error, a decider's reason,

with `[typed 12 chars: text]`. The kind is `password` for a password field,
`credential` for a line the credentials rule asked about, `payment` for one
the payments rule asked about, `card number` for 13 to 19 digits that pass
the card checksum, and `text` otherwise. The values are held in this
process's memory only, the newest `MAX_VALUES`, and are never written.
"""

from __future__ import annotations

import re
import sys
import threading
from collections import OrderedDict
from typing import Any, TextIO

MAX_VALUES = 512
# Values shorter than this are scrubbed only inside type lines: a two-letter
# value ("ok", "42") would also scrub every ordinary word or number like it.
MIN_VALUE_CHARS = 3
# Values shorter than this are scrubbed only as a whole word, so a typed
# "done" does not eat the middle of "undone". Longer ones go wherever they are.
WORD_ONLY_BELOW = 6
KINDS = ("text", "payment", "credential", "password", "card number")  # weakest first

_lock = threading.Lock()
_values: OrderedDict[str, str] = OrderedDict()
_pattern: re.Pattern[str] | None = None

_QUOTES = {'"': '"', "'": "'", "“": "”", "”": "”", "‘": "’", "’": "’", "`": "`"}
# type / write, an optional element id, a space or a colon, then a quote: the
# rest of the line is the value (to its closing quote when there is one). The
# space or colon keeps a JSON key ("type": "object") out.
_TYPE_LINE = re.compile(r"""\b(type|write)(\s*#\s*\d+)?(?:\s+|\s*:\s*)(["'“”‘’`])([^\r\n]*)""", re.I)
# The unquoted forms the parser also takes (`type hunter2`, `type: hunter2`,
# `type #3 hunter2`), lowercase like a command, where a command line stands:
# at the start of a line (after bullets), after ": " (a summary, an error) or
# after two spaces (a printed command, a table column).
_TYPE_BARE = re.compile(
    r"""(?:^|(?<=: )|(?<=  ))([\s>*`-]*)(type|write)(\s*#\s*\d+)?(?:\s*:\s*|\s+)(?![\[#"'“”‘’`])([^\r\n]+)""", re.M
)
_PLACEHOLDER = re.compile(r"\[typed \d+ chars?: [a-z ]+\]")


def kind_of(value: str, hint: str = "text") -> str:
    """The kind a placeholder names: a card number by its shape, else `hint`."""
    digits = re.sub(r"[\s-]", "", value)
    if 13 <= len(digits) <= 19 and digits.isdigit() and _luhn(digits):
        return "card number"
    return hint if hint in KINDS else "text"


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def placeholder(value: str, kind: str | None = None) -> str:
    """`[typed 12 chars: text]`: what is kept of a typed value."""
    n = len(value)
    return f"[typed {n} char{'' if n == 1 else 's'}: {kind or _known_kind(value)}]"


def _known_kind(value: str) -> str:
    with _lock:
        hint = _values.get(value, "text")
    return kind_of(value, hint)


def remember(value: Any, kind: str = "text") -> None:
    """Scrub `value` from everything written from now on. A stronger kind
    (a password) replaces a weaker one (text) for the same value."""
    global _pattern
    if not isinstance(value, str) or not value:
        return
    kind = kind if kind in KINDS else "text"
    with _lock:
        old = _values.pop(value, None)
        if old is not None and KINDS.index(old) > KINDS.index(kind):
            kind = old
        _values[value] = kind
        while len(_values) > MAX_VALUES:
            _values.popitem(last=False)
        _pattern = None


def forget_all() -> None:
    """Drop every remembered value (tests)."""
    global _pattern
    with _lock:
        _values.clear()
        _pattern = None


def _value_pattern() -> re.Pattern[str] | None:
    global _pattern
    with _lock:
        if _pattern is None:
            parts = []
            # Longest first, so a value that holds a shorter one is replaced whole.
            for v in sorted((v for v in _values if len(v) >= MIN_VALUE_CHARS), key=len, reverse=True):
                e = re.escape(v)
                parts.append(rf"(?<!\w){e}(?!\w)" if len(v) < WORD_ONLY_BELOW else e)
            _pattern = re.compile("|".join(parts)) if parts else re.compile(r"(?!)")
        return _pattern


def _line(m: re.Match[str]) -> str:
    verb, el, quote, body = m.group(1), m.group(2) or "", m.group(3), m.group(4)
    end = body.rfind(_QUOTES.get(quote, quote))
    value, tail = (body[:end], body[end + 1 :]) if end >= 0 else (body, "")
    if _PLACEHOLDER.fullmatch(value.strip()):
        return m.group(0)
    return f"{verb}{el} {placeholder(value)}{tail}"


def scrub(text: Any) -> Any:
    """`text` with every typed value replaced by its placeholder. Anything
    that is not a string comes back as it is."""
    if not isinstance(text, str) or not text:
        return text
    out = _TYPE_LINE.sub(_line, text)
    out = _TYPE_BARE.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3) or ''} {placeholder(m.group(4))}", out)
    pattern = _value_pattern()
    if pattern is not None and pattern.pattern != "(?!)":
        out = pattern.sub(lambda m: placeholder(m.group(0)), out)
    return out


class ScrubbedStream:
    """A text stream that scrubs what is written to it, then passes it on."""

    def __init__(self, inner: TextIO):
        self._inner = inner

    def write(self, s: str) -> int:
        self._inner.write(scrub(s))
        return len(s)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def scrub_console() -> None:
    """Scrub everything this process prints on stdout and stderr (the brain
    the app starts: its output is brain.log). Safe to call twice."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is not None and not isinstance(stream, ScrubbedStream):
            setattr(sys, name, ScrubbedStream(stream))


def scrub_obj(obj: Any, keep: frozenset[str] = frozenset()) -> Any:
    """`scrub` on every string in nested dicts, lists and tuples. Dict keys
    and the values of the keys in `keep` stay as they are."""
    if isinstance(obj, str):
        return scrub(obj)
    if isinstance(obj, dict):
        return {k: (v if k in keep else scrub_obj(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub_obj(v) for v in obj]
    return obj
