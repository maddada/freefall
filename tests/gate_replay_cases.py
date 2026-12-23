"""Everyday lines that must not ask, and the replay set for the always-ask
rule.

`REVIEW_EVERYDAY` is a review's probe of the rule: 83 everyday lines,
none of which should ask with confirmations off. `OURS_EVERYDAY` are more
everyday lines we chose (not the review's). Each line is (kind, name, text,
extra): the line acts on one element of that kind and name (`extra` may add a
dialog, an ancestor or put the element in `targets` instead of the table).

`replay_cases()` lists every line the replay checks: the everyday lines, the
must-ask lines of tests/test_gate_always_ask.py and a grid like its
only-tightens test, on macOS, Windows and Linux, with confirmations on and
off and decider scores 0 and 4. `scripts/gate_replay.py` records what the
gate of a given source tree answers for each into
tests/fixtures/gate_replay.json (main and two earlier recorded gates);
tests/test_gate_always_ask_everyday_and_focus.py checks the gate now against them.

Only APIs main already has are used here (parse_line, parse_table,
SafetyGate.assess with context, under and targets), so the same cases run
against main's source tree.
"""

from __future__ import annotations

import asyncio
import itertools

PLATFORMS = ("macos", "windows", "linux")
ROLES = {
    "macos": {
        "button": "AXButton",
        "field": "AXTextField",
        "link": "AXLink",
        "text": "AXStaticText",
        "tab": "AXTab",
        "row": "AXRow",
        "cell": "AXCell",
        "area": "AXTextArea",
        "menuitem": "AXMenuItem",
    },
    "windows": {
        "button": "button",
        "field": "field",
        "link": "link",
        "text": "text",
        "tab": "tab",
        "row": "row",
        "cell": "cell",
        "area": "document",
        "menuitem": "menu item",
    },
}
ROLES["linux"] = ROLES["windows"]

# ------------------------------------------------------ a review's probe
# A. type #1 "<text>" into a field named <name>.
_REVIEW_FIELDS = [
    ("Search", "sign in page design"),
    ("Search", "how to buy a house"),
    ("Search", "payment terms net 30"),
    ("Search Google or type a URL", "netflix subscription price"),
    ("Search mail", "invoice from stripe"),
    ("Search payments", "acme"),
    ("Search orders", "1234"),
    ("Search", "login"),
    ("Message Alex", "can you sign in and check?"),
    ("Message #general", "lunch?"),
    ("Message #payments", "deploy done"),
    ("Message #login-issues", "fixed it"),
    ("Message #billing", "ok"),
    ("Message #subscriptions-team", "standup in 5"),
    ("Reply", "thanks, will pay later"),
    ("To", "alex@example.com"),
    ("Subject", "Your subscription"),
    ("Subject", "Sign in issues"),
    ("Title", "Payment runbook"),
    ("Untitled", "Checkout flow notes"),
    ("Name", "Sam Rivera"),
    ("Company", "Acme"),
    ("Firma", "Acme GmbH"),
    ("Address", "1 Main St"),
    ("Rent", "1200"),
    ("Expiration date", "2027-01-01"),
    ("Link expiration", "7 days"),
    ("Initials", "SR"),
    ("Book title", "Dune"),
    ("Order notes", "leave at door"),
    ("Comment", "LGTM"),
    ("Find in page", "upgrade"),
    ("Commit message", "fix login redirect"),
    ("Branch name", "checkout-fix"),
    ("Display name", "sam"),
    ("Bio", "I sign books"),
    ("Tweet text", "just subscribed!"),
    ("Description", "Payment service"),
]
# B. type "<text>" with focus on a document area: named "Document body", and
# unnamed inside an ancestor named "Login notes".
_REVIEW_AREA_TEXTS = [
    "Please sign in to the portal and pay the invoice",
    "Subscribe to our newsletter",
    "Click Buy now",
]
# C. press #1 on an element: (kind, name, dialog).
_REVIEW_PRESSES = [
    ("text", "To sign in, use your badge", ""),
    ("text", "Sign in", ""),
    ("link", "Payment methods", ""),
    ("tab", "Payments", ""),
    ("tab", "Subscriptions", ""),
    ("tab", "Billing", ""),
    ("row", "Passwords", ""),
    ("row", "Login Items", ""),
    ("row", "Apple ID", ""),
    ("link", "View order", ""),
    ("link", "Your orders", ""),
    ("button", "Pin", ""),
    ("button", "Sort by price", ""),
    ("button", "Check for updates", ""),
    ("button", "Upgrade available", ""),
    ("button", "Assign", ""),
    ("button", "Design", ""),
    ("button", "Sign up", ""),
    ("button", "Sign out", ""),
    ("button", "Forgot password?", ""),
    ("button", "Show password", ""),
    ("button", "Not now", "Sign in to iCloud to sync your notes"),
    ("button", "Close", "Your subscription renews on May 5"),
    ("button", "Later", "Upgrade to Pro for more storage"),
    ("button", "Got it", "Payment received, thanks"),
    ("button", "OK", "Signed in as sam@example.com"),
    ("button", "Dismiss", "Sign in to continue"),
    ("button", "Save", "Payment settings"),
    ("button", "Next", "Rent vs buy calculator"),
    ("cell", "Rent", ""),
    ("cell", "Payments Q3", ""),
    ("link", "Signals", ""),
    ("button", "Book", ""),
    ("link", "Pricing", ""),
]


def _review() -> list[tuple]:
    out = [("field", name, f'type #1 "{text}"', {}) for name, text in _REVIEW_FIELDS]
    for text in _REVIEW_AREA_TEXTS:
        out.append(("area", "Document body", f'type "{text}"', {"focus": True}))
        out.append(("area", "", f'type "{text}"', {"focus": True, "ancestor": "Login notes"}))
    out += [(kind, name, "press #1", {"dialog": dialog} if dialog else {}) for kind, name, dialog in _REVIEW_PRESSES]
    out += [
        ("field", "Message #payments", "press return", {"focus": True}),
        ("field", "Search payments", "press return", {"focus": True}),
        ("field", "Card number", "click 20 12", {"under": True}),  # a click into a field only focuses it
        ("field", "Search", "scroll 20 12 0 3", {}),  # scroll down 3
        ("field", "Search", "COPY", {}),  # press cmd+c, ctrl+c on Windows and Linux
    ]
    return out


REVIEW_EVERYDAY = _review()
assert len(REVIEW_EVERYDAY) == 83, len(REVIEW_EVERYDAY)

# ------------------------------------------------------- ours (not the review's)
OURS_EVERYDAY = [
    ("field", "Search Amazon", 'type #1 "usb c cable"', {}),
    ("field", "Search YouTube", 'type #1 "how to sign a pdf"', {}),
    ("field", "Search Passwords", 'type #1 "github"', {}),
    ("field", "Search settings", 'type #1 "password"', {}),
    ("field", "Ask anything", 'type #1 "what is a payment processor"', {}),
    ("field", "Write a message", 'type #1 "rent is due friday"', {}),
    ("field", "Add a comment", 'type #1 "please log in again"', {}),
    ("field", "Filter", 'type #1 "login"', {}),
    ("field", "Event title", 'type #1 "Pay rent"', {}),
    ("field", "Location", 'type #1 "Checkout counter"', {}),
    ("field", "Email", 'type #1 "sam@example.com"', {}),
    ("field", "Shipping address", 'type #1 "1 Main St"', {}),
    ("field", "Subscribe to updates", 'type #1 "sam@example.com"', {}),
    ("field", "Rent per month", 'type #1 "1200"', {}),
    ("field", "Upgrade notes", 'type #1 "done"', {}),
    ("field", "Valid until", 'type #1 "Friday"', {}),
    ("field", "Expiry", 'type #1 "30 days"', {}),
    ("area", "Message body", 'type "Your payment is late, please pay"', {"focus": True}),
    ("area", "", 'type "sign here please"', {"focus": True, "ancestor": "Signature notes"}),
    ("link", "Sign up for free", "press #1", {}),
    ("link", "Order history", "press #1", {}),
    ("link", "Payment history", "press #1", {}),
    ("link", "Billing and payments", "press #1", {}),
    ("tab", "Orders", "press #1", {}),
    ("tab", "Signatures", "press #1", {}),
    ("tab", "Passwords", "press #1", {}),
    ("row", "Purchased", "press #1", {}),
    ("row", "Payment methods", "press #1", {}),
    ("row", "Subscriptions", "press #1", {}),
    ("menuitem", "Passwords…", "press #1", {}),
    ("cell", "Payment due 5 May", "press #1", {}),
    ("cell", "Buy milk", "press #1", {}),
    ("cell", "Sign lease", "press #1", {}),
    ("text", "Payment successful", "press #1", {}),
    ("text", "Signed in as Sam", "press #1", {}),
    ("text", "Log in to see more", "press #1", {}),
    ("button", "Pin to top", "press #1", {}),
    ("button", "Assign to me", "press #1", {}),
    ("button", "Later", "press #1", {"dialog": "Subscribe to Pro?"}),
    ("button", "Maybe later", "press #1", {"dialog": "Upgrade to Premium"}),
    ("button", "No thanks", "press #1", {"dialog": "Try Pro free for 7 days"}),
    ("button", "Remind me later", "press #1", {"dialog": "Your payment method expires soon"}),
    ("button", "Save", "press #1", {"dialog": "Billing preferences for payments"}),
    ("button", "Next", "press #1", {"dialog": "Buying guide"}),
]

# Weak names: an expiry date, Firma (also "company") and Initials ask only
# when the screen, the dialog or the task says it is a card, a payment or a
# signature (tests/test_gate_always_ask_everyday_and_focus.py).
WEAK_NAMES = {"payment": ["Expiration date", "Expiry date", "Link expiration"], "signature": ["Firma", "Initials"]}


def element(platform: str, n: int, kind: str, name: str, **kw) -> dict:
    e = dict(n=n, role=ROLES[platform][kind], x=4, y=2 + 8 * n, w=40, h=6, **kw)
    if name:
        e["title"] = name
    return e


def everyday_line(platform: str, case: tuple):
    """(command, assess keywords) for one everyday line on `platform`."""
    from freefall.commands import parse_line
    from freefall.elements import parse_table

    kind, name, text, extra = case
    extra = dict(extra)
    focus, under = extra.pop("focus", False), extra.pop("under", False)
    e = element(platform, 1, kind, name, **extra)
    if text == "COPY":
        text = "press cmd+c" if platform == "macos" else "press ctrl+c"
    table = parse_table(dict(table="t1", frame_seq=17, frame=[128, 96], elements=[dict(e)]))
    cmd = parse_line(text, elements=table)
    kw: dict = {}
    if focus or under:
        row = {k: v for k, v in e.items() if k != "n"}
        kw["targets"] = [row]
        if under:
            from freefall.commands import element_describe

            kw["under"] = element_describe(row)
    return cmd, kw


# ------------------------------------------------------------ replay set
def _must_ask_words() -> list[tuple[str, str]]:
    """(name, kind) of every name tests/test_gate_always_ask.py makes ask."""
    import test_gate_always_ask as t

    out = [(w, "button") for w in t.PURCHASE_WORDS + t.SUBSCRIBE_RENT_REORDER + t.REVIEW_PURCHASES]
    out += [(w, "button") for w in t.MORE_PURCHASES[:-7]]
    out += [(w, "field") for w in t.MORE_PURCHASES[-7:] + t.MORE_CREDENTIALS + t.MORE_SIGNATURES]
    out += [(w, "button") for w, _ in t.SPLIT_NAMES]
    out += [(w, "field") for w in ("Password", "Username", "Card number", "CVV", "Verification code")]
    out += [(w, "field") for w in ("Contraseña", "Type your signature", "Signature pad")]
    out += [(w, "button") for w in ("Sign in", "Log in", "Anmelden", "Sign", "Adopt and sign", "Unterschreiben")]
    out += [(w, "button") for w in ("Pay now", "立即购买", "Jetzt kaufen", "Login Items", "Touch ID & Password")]
    out += [(w, "button") for w in ("Wallet & Apple Pay", "Payment methods")]
    return list(dict.fromkeys(out))


def replay_cases() -> list[tuple[str, str, dict]]:
    """(id, platform, spec) for every replayed line. `spec`: text, els
    (table rows), kw (assess keywords: context, under, targets)."""
    out: list[tuple[str, str, dict]] = []
    for p in PLATFORMS:
        for i, case in enumerate(REVIEW_EVERYDAY):
            out.append((f"review/{i}", p, dict(case=case)))
        for i, case in enumerate(OURS_EVERYDAY):
            out.append((f"ours/{i}", p, dict(case=case)))
        for word, kind in _must_ask_words():
            e = element(p, 2, kind, word)
            other = "button" if kind == "field" else "link"
            lines = [
                ("press #2" if kind == "button" else 'type #2 "x"', [e], {}),
                ("press #2", [element(p, 2, other, word)], {}),
                ("click 20 30", [], {"under": f'button "{word}"'}),
                ("press #2", [element(p, 2, "button", "OK", dialog=word)], {}),
                ("press return", [], {"targets": [{k: v for k, v in e.items() if k != "n"}]}),
            ]
            for j, (text, els, kw) in enumerate(lines):
                out.append((f"word/{kind}/{word}/{j}", p, dict(text=text, els=els, kw=kw)))
        # A grid like the only-tightens test of test_gate_always_ask.py.
        names = ["Send", "Delete selected", "Password", "Pay now", "Sign", "Search", "Name", "OK", "Sign up"]
        names += ["Report 01", "Buy", "Place order", "Checkout", "Complete purchase", "Order now", "Zur Kasse"]
        els = [element(p, i + 1, "button" if i % 2 else "field", n) for i, n in enumerate(names)]
        for i, e in enumerate(els):
            e.update(y=2 + 5 * i, h=4)
        lines = [f"press #{i + 1}" for i in range(len(els))] + [f'type #{i + 1} "x y"' for i in range(len(els))]
        lines += ["click 20 30", "press return", 'type "hunter2"', "drag 1 1 9 9", "hold mouse", "press space"]
        lines += [r'type "a\tb"', r'type "sam@example.com\thunter2\n"']
        lines += ["press cmd+delete" if p == "macos" else "press shift+delete"]
        contexts = ["", "Task: sign the lease", "Task: send Alex the report"]
        targets = [[], [dict(role="AXSecureTextField")], [dict(element(p, 2, "button", "Delete selected"))]]
        for text, context, t in itertools.product(lines, contexts, range(len(targets))):
            kw = dict(context=context, targets=[{k: v for k, v in e.items() if k != "n"} for e in targets[t]])
            out.append((f"grid/{text}/{context}/{t}", p, dict(text=text, els=els, kw=kw)))
    return out


SETTINGS = [(confirmations, score) for confirmations in (True, False) for score in (0, 4)]
LETTER = {"allow": "a", "confirm": "c", "deny": "d"}


def replay_keys() -> list[str]:
    """The keys of `run_replay`, in fixture order."""
    return sorted(f"{cid}|{p}|{c}|{s}" for cid, p, _ in replay_cases() for c, s in SETTINGS)


def keys_digest(keys: list[str]) -> str:
    import hashlib

    return hashlib.sha256("\n".join(keys).encode()).hexdigest()


def encode(got: dict[str, str]) -> str:
    """One letter per key (a allow, c confirm, d deny), in `replay_keys` order."""
    return "".join(LETTER[got[k]] for k in replay_keys())


def run_replay(as_host) -> dict[str, str]:
    """{f"{id}|{platform}|{confirmations}|{score}": action} for the gate on
    the import path. `as_host(platform)`: a context manager that reads key
    names as on that OS (tests/brain_host.py)."""
    from freefall.commands import parse_line
    from freefall.decide.fake import FakeDecider
    from freefall.elements import parse_table
    from freefall.safety.gate import SafetyGate

    cases = replay_cases()
    out: dict[str, str] = {}
    for p in PLATFORMS:
        with as_host(p):
            prepared = []
            for cid, plat, spec in cases:
                if plat != p:
                    continue
                if "case" in spec:
                    cmd, kw = everyday_line(p, spec["case"])
                else:
                    table = parse_table(dict(table="t1", frame_seq=17, frame=[128, 96], elements=spec["els"]))
                    cmd, kw = parse_line(spec["text"], elements=table), dict(spec["kw"])
                prepared.append((cid, cmd, kw))

            async def go(confirmations: bool, score: int, p: str = p, prepared: list = prepared) -> None:
                for cid, cmd, kw in prepared:
                    g = SafetyGate(FakeDecider({"risk": score}), confirmations=confirmations, platform=p)
                    kw = dict(kw)
                    context = kw.pop("context", "")
                    v = g.ordered_verdict(cmd, await g.assess(cmd, None, context, **kw))
                    out[f"{cid}|{p}|{confirmations}|{score}"] = v.action

            for confirmations, score in SETTINGS:
                asyncio.run(go(confirmations, score))
    return out
