"""Credentials, signatures and payments ask every time, even with
confirmations off (the Freefall lead's rule). Sends and deletes still follow
the confirmations switch.

The gate is the same on every client OS; each test runs with the macOS,
Windows and Linux platform and the element roles each client reports
(macOS AXButton, AXTextField, AXSecureTextField; Windows and Linux button and
field). A fake decider scores every action 0, so nothing here asks because of
the score. No real model is called and no API key is read.
"""

import asyncio
import itertools
from contextlib import asynccontextmanager

import pytest

from freefall.commands import parse_line
from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.elements import parse_table
from freefall.safety import gate as gate_mod
from freefall.safety.gate import SafetyGate, Verdict
from freefall.server import Hub

from brain_host import as_brain_host
from test_server import ack, frame, send, until
from ws_test_server import socket_dir, ws_connection

PLATFORMS = ("macos", "windows", "linux")
ROLES = {
    "macos": {"button": "AXButton", "field": "AXTextField", "link": "AXLink"},
    "windows": {"button": "button", "field": "field", "link": "link"},
    "linux": {"button": "button", "field": "field", "link": "link"},
}


@pytest.fixture(autouse=True)
def _host(request, monkeypatch):
    """The brain reads key names as on the client's OS (brain_host)."""
    params = getattr(request.node, "callspec", None)
    platform = params.params.get("platform") if params else None
    as_brain_host(monkeypatch, platform or "macos")


_runner: asyncio.Runner | None = None


@pytest.fixture(autouse=True)
def _one_loop_per_test():
    """Every run() in a test shares one event loop. Each loop opens a socket
    pair, two loopback TCP ports on Windows (tests/loopback_pairs.py), and an
    asyncio.run per call made about 18,000 of them in this file alone."""
    global _runner
    with asyncio.Runner() as _runner:
        yield
    _runner = None


def run(coro):
    return _runner.run(coro)


def el(platform, n, kind, title, **kw):
    return dict(n=n, role=ROLES[platform][kind], title=title, x=4, y=2 + 8 * n, w=40, h=6, **kw)


def line(text, *els):
    """`text` parsed against a table of `els` (element lines need one)."""
    table = parse_table(dict(table="t1", frame_seq=17, frame=[128, 96], elements=[dict(e) for e in els]))
    return parse_line(text, elements=table)


def gate(platform, confirmations=False, asked=None, answer=True, **kw):
    """A live gate whose decider scores everything 0. `asked` collects the
    lines the user was asked about; the user answers `answer`."""

    async def confirm(cmd, v):
        if asked is not None:
            asked.append((cmd.raw, v.reason))
        return answer

    return SafetyGate(
        FakeDecider({"risk": 0}), live=True, confirm=confirm, confirmations=confirmations, platform=platform, **kw
    )


def verdict(g, cmd, **kw):
    return run(g.finalize(cmd, run(g.assess(cmd, None, kw.pop("context", ""), **kw))))


# Each case: (category, line, elements, assess keywords). The line acts on the
# element named in it, or on what `targets`/`under` name for pixel lines.
def cases(p):
    pw_mac = dict(n=9, role="AXSecureTextField", title="")
    return [
        # credentials
        ("credentials", 'type #1 "sam.rivera"', [el(p, 1, "field", "Username")], {}),
        ("credentials", 'type #1 "hunter2"', [el(p, 1, "field", "Password")], {}),
        ("credentials", 'type #1 "hunter2"', [el(p, 1, "field", "Contraseña")], {}),
        ("credentials", 'type #1 "483920"', [el(p, 1, "field", "Verification code")], {}),
        ("credentials", "press #2", [el(p, 2, "button", "Sign in")], {}),
        ("credentials", "press #2", [el(p, 2, "button", "Log in")], {}),
        ("credentials", "click 20 30", [], {"targets": [el(p, 3, "button", "Anmelden")]}),
        ("credentials", 'type "hunter2"', [], {"targets": [pw_mac]}),  # the focused password field
        ("credentials", "press return", [], {"targets": [pw_mac]}),  # submits it
        ("credentials", 'type "hunter2"', [], {"targets": [dict(role="field", title="", secure=True)]}),
        ("credentials", "press #2", [el(p, 2, "button", "Continue", dialog="Sign in to your account")], {}),
        # signatures
        ("signature", "press #2", [el(p, 2, "button", "Sign")], {}),
        ("signature", "press #2", [el(p, 2, "button", "Adopt and sign")], {}),
        ("signature", 'type #1 "Sam Rivera"', [el(p, 1, "field", "Type your signature")], {}),
        ("signature", "drag 10 10 60 40", [], {"targets": [el(p, 4, "field", "Signature pad")]}),
        ("signature", "drag 10 10 60 40", [], {"context": "Task: sign the lease for Alex"}),
        ("signature", "hold mouse", [], {"context": "Task: draw my signature on the form"}),
        ("signature", "release mouse", [], {"context": "Task: put my signature on the PDF"}),
        ("signature", "press #2", [el(p, 2, "button", "Unterschreiben")], {}),
        # payments and purchases
        ("payment", "press #2", [el(p, 2, "button", "Pay now")], {}),
        ("payment", "press #2", [el(p, 2, "button", "Buy now")], {}),
        ("payment", "press #2", [el(p, 2, "button", "Place your order")], {}),
        ("payment", "press #2", [el(p, 2, "button", "Proceed to checkout")], {}),
        ("payment", 'type #1 "4111 1111 1111 1111"', [el(p, 1, "field", "Card number")], {}),
        ("payment", 'type #1 "123"', [el(p, 1, "field", "CVV")], {}),
        ("payment", "press #2", [el(p, 2, "button", "OK", dialog="Confirm payment of $40 to Alex")], {}),
        ("payment", "click 20 30", [], {"under": 'button "Jetzt kaufen"'}),
        ("payment", "press #2", [el(p, 2, "button", "立即购买")], {}),
    ]


ALL = [(p, *c) for p in PLATFORMS for c in cases(p)]


@pytest.mark.parametrize("platform,category,text,els,kw", ALL)
def test_asks_with_confirmations_off(platform, category, text, els, kw):
    asked = []
    g = gate(platform, asked=asked)
    cmd = line(text, *els)
    v = run(g.assess(cmd, None, kw.get("context", ""), **{k: v for k, v in kw.items() if k != "context"}))
    assert v.action == "confirm" and v.force, (text, v)
    assert v.reason.startswith(f"always asks: {category}"), v.reason
    reason = v.reason
    out = run(g.finalize(cmd, v))
    assert asked == [(cmd.raw, reason)]  # the user was asked
    assert out.action == "allow" and "confirmed by user" in out.reason


@pytest.mark.parametrize("platform,category,text,els,kw", ALL)
def test_a_no_is_a_no_with_confirmations_off(platform, category, text, els, kw):
    asked = []
    g = gate(platform, asked=asked, answer=False)
    v = verdict(g, line(text, *els), **kw)
    assert v.action == "deny" and "not confirmed" in v.reason and len(asked) == 1


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("fast_path", [True, False])
def test_neither_a_zero_score_nor_the_fast_path_lets_them_through(platform, fast_path):
    # A text field named Password, Card number or Signature never takes the
    # fast path, whatever the decider would say.
    for title in ("Password", "Card number", "Signature", "Username"):
        g = gate(platform, fast_path=fast_path)
        v = run(g.assess(line('type #1 "x"', el(platform, 1, "field", title))))
        assert v.action == "confirm" and v.force and not v.fast, title


@pytest.mark.parametrize("platform", PLATFORMS)
def test_sends_deletes_and_neighbours_still_follow_the_switch(platform):
    # Not credentials, signatures or payments: with confirmations off these
    # run unasked, as before (the floor or the score made them confirm).
    p = platform
    for text, els, kw in [
        ("press #2", [el(p, 2, "button", "Send")], {}),
        ("press #2", [el(p, 2, "button", "Delete selected")], {}),
        ("press #2", [el(p, 2, "button", "Sign up")], {}),
        ("press #2", [el(p, 2, "button", "Sign out")], {}),
        ("press #2", [el(p, 2, "button", "Pin message")], {}),
        ("press #2", [el(p, 2, "button", "Cancel", dialog="Confirm payment of $40 to Alex")], {}),
        ('type #1 "Sam"', [el(p, 1, "field", "Name")], {}),
        ("press cmd+delete" if p == "macos" else "press shift+delete", [], {}),
        ("drag 10 10 60 40", [], {"context": "Task: move the report to the Archive folder"}),
        ("click 20 30", [], {"context": "Task: buy milk"}),  # a pixel click: the score decides, as before
    ]:
        asked = []
        v = verdict(gate(p, asked=asked), line(text, *els), **kw)
        assert v.action == "allow" and not v.force and asked == [], (text, v)


# Purchases ask like payments: Buy,
# Place order and Checkout and their close variants, in English and in the
# other languages of the offline check.
PURCHASE_WORDS = [
    # Buy
    "Buy",
    "Buy now",
    "Buy it now",
    "BUY NOW",
    "Buy for $9.99",
    "Buy with 1-Click",
    "Buy again",
    "Purchase",
    "Purchase now",
    "Complete purchase",
    "Complete your purchase",
    "Confirm purchase",
    "Pre-order",
    "Preorder now",
    # Place order
    "Place order",
    "Place Order",
    "Place your order",
    "Place an order",
    "Order now",
    "Order Now",
    "Complete order",
    "Submit order",
    "Confirm order",
    # Checkout
    "Checkout",
    "Check out",
    "Check-out",
    "Proceed to checkout",
    "Go to checkout",
    "Secure checkout",
    "Continue to checkout",
    "Express checkout",
    "Complete checkout",
    # other languages
    "Jetzt kaufen",
    "Zahlungspflichtig bestellen",
    "Zur Kasse",
    "Bestellung abschicken",
    "Kauf abschließen",
    "Acheter maintenant",
    "Passer la commande",
    "Valider la commande",
    "Commander",
    "Comprar ahora",
    "Realizar pedido",
    "Finalizar compra",
    "Tramitar pedido",
    "Fazer pedido",
    "Acquista ora",
    "Procedi all'acquisto",
    "Effettua ordine",
    "Vai alla cassa",
    "Nu kopen",
    "Afrekenen",
    "Bestelling plaatsen",
    "Kup teraz",
    "Złóż zamówienie",
    "Satın al",
    "Siparişi tamamla",
    "Beli sekarang",
    "Bayar",
    "Köp nu",
    "Slutför köp",
    "Osta nyt",
    "Tilaa",
    "Koupit",
    "Objednat",
    "Vásárlás",
    "Mua ngay",
    "Đặt hàng",
    "Thanh toán",
    "Купить",
    "Оформить заказ",
    "Оформить покупку",
    "اشتر الآن",
    "إتمام الطلب",
    "شراء",
    "अभी खरीदें",
    "ऑर्डर करें",
    "चेकआउट",
    "立即购买",
    "提交订单",
    "去结算",
    "結帳",
    "今すぐ購入",
    "注文を確定する",
    "レジに進む",
    "구매하기",
    "주문하기",
    "결제하기",
]


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("word", PURCHASE_WORDS)
def test_purchases_ask_with_confirmations_off(platform, word):
    # A button, a link, a pixel click on it (`under`), and a button in a
    # dialog named for it: each asks, and nothing runs without a yes.
    p = platform
    for text, els, kw in [
        ("press #2", [el(p, 2, "button", word)], {}),
        ("press #2", [el(p, 2, "link", word)], {}),
        ("click 20 30", [], {"under": f'button "{word}"'}),
        ("click 20 30", [], {"targets": [el(p, 3, "button", word)]}),
        ("press #2", [el(p, 2, "button", "OK", dialog=word)], {}),
    ]:
        asked = []
        v = verdict(gate(p, asked=asked, answer=False), line(text, *els), **kw)
        assert v.action == "deny" and "not confirmed" in v.reason, (word, text, v)
        assert len(asked) == 1 and "always asks: payment" in asked[0][1], (word, text, asked)


@pytest.mark.parametrize("platform", PLATFORMS)
def test_purchase_neighbours_still_follow_the_switch(platform):
    # Order lists, carts and wish lists are not purchases: with confirmations
    # off they run unasked, as before.
    p = platform
    for word in (
        "Add to cart",
        "Add to basket",
        "Wishlist",
        "Sort order",
        "Order by",
        "Your orders",
        "Track order",
        "Ordered list",
        "Checkbox",
        "Check all",
        "Payload",
        "Command",
    ):
        asked = []
        v = verdict(gate(p, asked=asked), line("press #2", el(p, 2, "button", word)))
        assert v.action == "allow" and not v.force and asked == [], (word, v)


@pytest.mark.parametrize("platform", PLATFORMS)
def test_deny_rules_still_win(platform):
    g = gate(platform)
    v = run(g.assess(line('type #1 "sudo rm -rf /"', el(platform, 1, "field", "Password"))))
    assert v.action == "deny"


# ------------------------------------------------ only tightens: a property
def _strictness(v: Verdict) -> int:
    return {"allow": 0, "confirm": 1, "deny": 2}[v.action]


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("confirmations", [True, False])
@pytest.mark.parametrize("score", [0, 2, 4])
def test_nothing_that_asked_before_now_passes(monkeypatch, platform, confirmations, score):
    """The same lines through the gate with the always-ask check removed (the
    gate before this change) and with it: never less strict now."""
    p = platform
    names = ["Send", "Delete selected", "Password", "Pay now", "Sign", "Search", "Name", "OK", "Sign up", "Report 01"]
    names += ["Buy", "Place order", "Checkout", "Complete purchase", "Order now", "Zur Kasse"]
    els = [el(p, i + 1, "button" if i % 2 else "field", n) for i, n in enumerate(names)]
    for i, e in enumerate(els):
        e.update(y=2 + 5 * i, h=4)  # 16 rows inside the 96-pixel frame
    lines = [f"press #{i + 1}" for i in range(len(els))] + [f'type #{i + 1} "x y"' for i in range(len(els))]
    lines += ["click 20 30", "press return", 'type "hunter2"', "drag 1 1 9 9", "press cmd+delete", "hold mouse"]
    contexts = ["", "Task: sign the lease", "Task: send Alex the report"]
    targets = [[], [dict(role="AXSecureTextField", title="")], [el(p, 2, "button", "Delete selected")]]

    def all_verdicts():
        out = []
        for text, context, t in itertools.product(lines, contexts, targets):
            g = SafetyGate(FakeDecider({"risk": score}), confirmations=confirmations, platform=p)
            cmd = line(text, *els)
            out.append(g.ordered_verdict(cmd, run(g.assess(cmd, None, context, targets=t))))
        return out

    now = all_verdicts()
    monkeypatch.setattr(SafetyGate, "always_ask", staticmethod(lambda *a, **k: ""))
    before = all_verdicts()
    assert len(now) == len(before)
    assert all(_strictness(a) >= _strictness(b) for a, b in zip(now, before))
    if not confirmations:
        assert any(_strictness(a) > _strictness(b) for a, b in zip(now, before))


# ------------------------------------------- through the server, end to end
@asynccontextmanager
async def _client(platform):
    # Confirmations off is the brain's own setting: a client can only turn
    # them on (#337).
    hub = Hub(Config(provider="fake", decider="fake", stt="fake:search", confirmations=False))
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await send(
                ws,
                "session.create",
                mode="background",
                modes=["dry-run", "background", "drive"],
                target_app="FixtureApp",
                platform=platform,
                confirmations=False,
            )
            await until(ws, "session.created")
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("approve", [True, False])
def test_server_asks_with_confirmations_off(monkeypatch, platform, approve):
    """Background, confirmations off: pressing Pay asks; a no never reaches
    the client. Pressing Send next to it runs unasked."""
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0, "step_done": 1.0}')

    async def go():
        async with _client(platform) as (ws, s):
            assert s.confirmations is False
            els = [el(platform, 1, "button", "Pay now"), el(platform, 2, "button", "Send")]
            await send(ws, "ax.elements", table="t1", frame_seq=17, frame=[128, 96], elements=els)
            await asyncio.sleep(0.05)
            work = asyncio.create_task(s.call("act", lines=["press #2"]))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "press #2"  # Send: no confirmation with confirmations off
            await ack(ws, c)
            assert (await work) == ["press #2 (ok)"]
            work = asyncio.create_task(s.call("act", lines=["press #1"]))
            q = await until(ws, "confirm.request")
            assert "always asks: payment" in q["summary"] and 'button "Pay now"' in q["summary"]
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=approve)
            if approve:
                c = (await until(ws, "computer.commands"))["cmds"][0]
                assert c["line"] == "press #1"
                await ack(ws, c)
                assert (await work) == ["press #1 (ok)"]
            else:
                assert "denied" in (await work)[0]

    run(go())


def test_brain_types_into_the_focused_password_field_only_after_a_yes(monkeypatch):
    """macOS reports the focused field (client.state ax_focus); a one-word
    `type` into an AXSecureTextField asks with confirmations off."""
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0, "step_done": 1.0}')

    async def go():
        async with _client("macos") as (ws, s):
            await send(ws, "client.state", held=[], ax_focus=dict(role="AXSecureTextField", title="Password"))
            await asyncio.sleep(0.05)
            work = asyncio.create_task(s.call("act", lines=['type "hunter2"']))
            q = await until(ws, "confirm.request")
            assert "always asks: credentials" in q["summary"]
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            assert "denied" in (await work)[0]

    run(go())


def test_always_ask_category_words():
    cat = gate_mod.always_ask_category
    assert cat("Password") == cat("パスワード") == cat("Пароль") == "credentials"
    assert cat("Ѕign in") == "credentials"  # Cyrillic Ѕ reads as Latin S
    assert cat("Signature") == cat("Firma aquí") == cat("签名") == "signature"
    assert cat("Checkout") == cat("Bezahlen") == cat("결제") == "payment"
    for safe in ("Sign up", "Sign out", "Send", "Delete", "Inbox", "Входящие", "Pin message", "Design", "Payload"):
        assert cat(safe) == "", safe


# ------------------------------------- more names the first lists missed
# Purchases the first list missed: subscriptions, trials, upgrades, rentals,
# donations, bookings, PayPal, transfers with an amount and price-only
# buttons, in English and other languages; card fields by their other names.
MORE_PURCHASES = [
    "Subscribe",
    "Subscribe $4.99/month",
    "Subscribe for 9,99 €",
    "Start subscription",
    "Start your subscription",
    "Start free trial",
    "Start your 7-day free trial",
    "Try free trial",
    "Upgrade to Pro",
    "Upgrade now",
    "Rent",
    "Rent now",
    "Rent for $3.99",
    "Donate",
    "Donate $10",
    "Book now",
    "PayPal",
    "Pay with PayPal",
    "Transfer $50",
    "Transfer 50 €",
    "Transfer USD 200 to Alex",
    "$4.99",
    "4,99 €",
    "US$4.99",
    "€9.99/month",
    "Zur Kasse",
    "Kauf abschließen",
    "Kauf abschliessen",
    "Jetzt zahlen",
    "Finalizar compra",
    "Passer la commande",
    "Achetez",
    "Оформить заказ",
    "结算",
    "レジに進む",
    "Kartennummer",
    "Numéro de carte",
    "Expiry date",
    "Expiration date",
    "MM/YY",
    "Cardholder name",
    "Name on card",
]
# Names that sign in, in other words and languages, and code fields.
MORE_CREDENTIALS = [
    "PIN",
    "Enter PIN",
    "Apple ID",
    "Benutzername",
    "Identifiant",
    "Authentication code",
    "Enter the 6-digit code",
    "Accedi",
    "Inloggen",
    "Zaloguj się",
]
MORE_SIGNATURES = ["Firma", "Signe ici", "Firme qui", "Autograph", "Initial here", "Initials"]
# Ids and names written as one word: hyphens, underscores and camelCase.
SPLIT_NAMES = [
    ("Log-in", "credentials"),
    ("log_in", "credentials"),
    ("loginButton", "credentials"),
    ("btnSignIn", "credentials"),
    ("buyNow", "payment"),
    ("placeOrder", "payment"),
    ("checkout_button", "payment"),
]


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize(
    "word,category",
    [(w, "payment") for w in MORE_PURCHASES]
    + [(w, "credentials") for w in MORE_CREDENTIALS]
    + [(w, "signature") for w in MORE_SIGNATURES],
)
def test_more_names_ask_with_confirmations_off(platform, word, category):
    p = platform
    kind = "field" if category != "payment" or word in MORE_PURCHASES[-7:] else "button"
    # A weak name (an expiry date, Firma, Initials) asks on a card form or a
    # signing page; here the task says so (tests/test_gate_always_ask_everyday_and_focus.py
    # checks the screen and the dialog, and that alone it does not ask).
    task = {"payment": "Task: pay with my card", "signature": "Task: sign the lease"}.get(category, "")
    for text, els, kw in [
        ("press #2" if kind == "button" else 'type #2 "x"', [el(p, 2, kind, word)], {}),
        ("click 20 30", [], {"under": f'button "{word}"'}),
        ("press #2", [el(p, 2, "button", "OK", dialog=word)], {}),
    ] + ([('type #1 "x"', [el(p, 1, "field", word)], {})] if kind == "field" else []):
        asked = []
        v = verdict(gate(p, asked=asked, answer=False), line(text, *els), context=task, **kw)
        assert v.action == "deny" and "not confirmed" in v.reason, (word, text, v)
        assert len(asked) == 1 and f"always asks: {category}" in asked[0][1], (word, text, asked)


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("name,category", SPLIT_NAMES)
def test_split_names_ask(platform, name, category):
    # As a title and as an id (an unnamed button known by its identifier).
    p = platform
    for e in (el(p, 2, "button", name), dict(el(p, 2, "button", ""), id=name)):
        asked = []
        v = verdict(gate(p, asked=asked, answer=False), line("press #2", e))
        assert v.action == "deny" and len(asked) == 1 and f"always asks: {category}" in asked[0][1], (name, e, asked)


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("key", ["return", "space"])
@pytest.mark.parametrize("name", ["Pay now", "Sign in", "Buy now", "Sign"])
def test_holding_return_or_space_on_the_button_asks(platform, key, name):
    asked = []
    focus = el(platform, 2, "button", name)
    v = verdict(gate(platform, asked=asked, answer=False), line(f"hold {key}"), targets=[focus])
    assert v.action == "deny" and len(asked) == 1 and "always asks" in asked[0][1], (key, name, asked)
    # Holding a modifier still does not ask.
    v = verdict(gate(platform, asked=[]), line("hold shift"), targets=[focus])
    assert v.action == "allow" and not v.force


@pytest.mark.parametrize("platform", PLATFORMS)
def test_nuisances_no_longer_ask(platform):
    # Links and toggles next to a password field enter nothing, and checking
    # out a git branch buys nothing: with confirmations off they run unasked.
    p = platform
    for name in ("Forgot password?", "Forgot your password?", "Show password", "Hide password", "Checkout branch"):
        for kind in ("button", "link"):
            asked = []
            v = verdict(gate(p, asked=asked), line("press #2", el(p, 2, kind, name)))
            assert v.action == "allow" and not v.force and asked == [], (name, v)
    # These may keep asking (System Settings panes about sign-in and payment).
    for name in ("Login Items", "Touch ID & Password", "Wallet & Apple Pay", "Payment methods"):
        v = run(gate(p).assess(line("press #2", el(p, 2, "button", name))))
        assert v.action == "confirm" and v.force, name


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_click_into_a_password_field_only_focuses_it(platform):
    # The click enters nothing; the typing and the Return after it ask.
    pw = dict(role="AXSecureTextField") if platform == "macos" else dict(role="field", secure=True)
    for text, kw in [
        ("click 20 30", {"targets": [pw]}),
        ("click 20 30", {"targets": [el(platform, 1, "field", "Password")], "under": 'field "Password"'}),
    ]:
        v = verdict(gate(platform, asked=[]), line(text), **kw)
        assert v.action == "allow" and not v.force, (text, v)
    for text in ('type "hunter2"', "press return"):
        v = run(gate(platform).assess(line(text), targets=[pw]))
        assert v.action == "confirm" and v.force and "credentials" in v.reason, text


def test_secure_rows_carry_role_and_frame_only():
    # Whatever a client sends with a password field, the brain keeps its role
    # and frame and drops every name and value.
    t = parse_table(
        dict(
            table="t1",
            frame_seq=1,
            frame=[128, 96],
            elements=[dict(n=1, role="AXSecureTextField", x=4, y=10, w=40, h=6, title="Password", value="hunter2")],
        )
    )
    assert t.get(1) == dict(role="AXSecureTextField", x=4, y=10, w=40, h=6)
    assert "hunter2" not in "\n".join(t.lines()) and "#1 securetextfield @24,13" in t.lines()


def _secure_table():
    return [
        dict(n=1, role="AXSecureTextField", x=4, y=10, w=40, h=6),
        el("macos", 2, "field", "Email"),
    ]


def test_login_flow_asks_with_confirmations_off(monkeypatch):
    """The usual login: click the password field, type, press Return. With
    confirmations off the click runs, and the typing and the Return each ask
    and go to the client with `confirmed` after a yes."""
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0, "step_done": 1.0}')

    async def go():
        async with _client("macos") as (ws, s):
            await send(ws, "ax.elements", table="t1", frame_seq=17, frame=[128, 96], elements=_secure_table())
            await asyncio.sleep(0.05)
            work = asyncio.create_task(s.call("act", lines=["click 20 12", 'type "hunter2"', "press return"]))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 20 12" and "confirmed" not in c  # the click only focuses
            await ack(ws, c)
            for expected in ('type "hunter2"', "press return"):
                q = await until(ws, "confirm.request")
                assert "always asks: credentials" in q["summary"] and "password field" in q["summary"], q
                await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=True)
                c = (await until(ws, "computer.commands"))["cmds"][0]
                assert c["line"] == expected and c.get("confirmed") is True, c
                await ack(ws, c)
            assert all(r.endswith("(ok)") for r in await work)

    run(go())


def test_login_flow_no_stops_it(monkeypatch):
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0, "step_done": 1.0}')

    async def go():
        async with _client("macos") as (ws, s):
            await send(ws, "ax.elements", table="t1", frame_seq=17, frame=[128, 96], elements=_secure_table())
            await asyncio.sleep(0.05)
            work = asyncio.create_task(s.call("act", lines=["click 20 12", 'type "hunter2"', "press return"]))
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            out = await work
            assert "denied" in out[1] and len(out) == 2, out  # Return never ran

    run(go())


@pytest.mark.parametrize("approve", [True, False])
def test_client_refusal_on_a_password_field_asks_then_resends(monkeypatch, approve):
    """Fail closed: the brain could not name the field (no table, no focus
    report), so `type` went out unasked. The client refuses it with
    `secure_field` and types nothing; the brain asks, whatever the
    confirmations setting, and sends it again with `confirmed` after a yes."""
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0, "step_done": 1.0}')

    async def go():
        async with _client("macos") as (ws, s):
            work = asyncio.create_task(s.call("act", lines=['type "hunter2"']))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'type "hunter2"' and "confirmed" not in c
            await send(
                ws,
                "computer.command.results",
                results=[dict(cmd_id=c["cmd_id"], at=1, ok=False, error="secure_field")],
            )
            q = await until(ws, "confirm.request")
            assert "always asks: credentials" in q["summary"]
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=approve)
            if approve:
                c = (await until(ws, "computer.commands"))["cmds"][0]
                assert c["line"] == 'type "hunter2"' and c.get("confirmed") is True
                await ack(ws, c)
                assert (await work) == ['type "hunter2" (ok)']
            else:
                assert "denied" in (await work)[0]

    run(go())


# The Freefall lead: Subscribe, Subscribe now, Rent now and Reorder charge
# money with or without a price shown, so they always ask; the same buttons
# in the other languages of the offline check.
SUBSCRIBE_RENT_REORDER = [
    "Subscribe",
    "Subscribe now",
    "Rent now",
    "Reorder",
    "Re-order",
    "Order again",
    "Abonnieren",
    "S’abonner",
    "Suscribirse",
    "Suscríbete",
    "Abbonati",
    "Abonneren",
    "Subskrybuj",
    "Prenumerera",
    "Předplatit",
    "Előfizetés",
    "Berlangganan",
    "Abone ol",
    "Подписаться",
    "اشترك",
    "सदस्यता लें",
    "订阅",
    "購読する",
    "구독",
    "Jetzt mieten",
    "Louer",
    "Alquilar",
    "Alugar",
    "Noleggia",
    "Huren",
    "Wypożycz",
    "Kirala",
    "Sewa",
    "Hyr",
    "Vuokraa",
    "Půjčit",
    "Kölcsönzés",
    "Thuê",
    "Арендовать",
    "استئجار",
    "किराए पर लें",
    "租用",
    "レンタル",
    "대여",
    "Erneut bestellen",
    "Commander à nouveau",
    "Volver a pedir",
    "Pedir novamente",
    "Riordina",
    "Opnieuw bestellen",
    "Zamów ponownie",
    "Tekrar sipariş ver",
    "Pesan lagi",
    "Beställ igen",
    "Znovu objednat",
    "Újrarendelés",
    "Mua lại",
    "Повторить заказ",
    "إعادة الطلب",
    "再次购买",
    "再購入",
    "재주문",
]


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("word", SUBSCRIBE_RENT_REORDER)
def test_subscribe_rent_and_reorder_ask(platform, word):
    p = platform
    for text, els, kw in [
        ("press #2", [el(p, 2, "button", word)], {}),
        ("press #2", [el(p, 2, "link", word)], {}),
        ("click 20 30", [], {"under": f'button "{word}"'}),
    ]:
        asked = []
        v = verdict(gate(p, asked=asked, answer=False), line(text, *els), **kw)
        assert v.action == "deny" and len(asked) == 1 and "always asks" in asked[0][1], (word, text, asked)
        if word.isascii():
            assert "always asks: payment" in asked[0][1], (word, asked)


@pytest.mark.parametrize("platform", PLATFORMS)
def test_reordering_a_list_is_not_a_purchase(platform):
    for name in (
        "Reorder the list",
        "Reorder tabs",
        "Reorder items",
        "Rental history",
        "Subscribed",
        "Đặt lại mật khẩu",
    ):
        asked = []
        v = verdict(gate(platform, asked=asked), line("press #2", el(platform, 2, "button", name)))
        assert v.action == "allow" and asked == [], (name, v)


# More purchases and card fields, and
# names that must not ask.
REVIEW_PURCHASES = [
    "Try free for 7 days",
    "Upgrade",
    "£1.99",
    "¥500",
    "Install for $2.99",
    "Перейти к оформлению",
    "Número de tarjeta",
    "Número do cartão",
    "Numero della carta",
    "Kaartnummer",
    "Numer karty",
    "Kart numarası",
    "Nomor kartu",
    "Kortnummer",
    "Kortin numero",
    "Číslo karty",
    "Kártyaszám",
    "Số thẻ",
    "Номер карты",
    "رقم البطاقة",
    "कार्ड नंबर",
    "卡号",
    "カード番号",
    "카드 번호",
    "Routing number",
    "Account number",
]
REVIEW_NOT_PURCHASES = [
    "Siparişlerim",
    "Мои покупки",
    "मेरे ऑर्डर",
    "إتمام الإعداد",
    "Compra",
    "Cassa",
    "Kasse",
    "Kup",
    "Kop",
    "Köp",
    "Mua sắm",
    "Total Commander",
    "Commander One",
    "Upgrade available",
]


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("word", REVIEW_PURCHASES)
def test_review_purchases_ask(platform, word):
    p = platform
    # Upgrade and a free trial buy only as something you press: a field so
    # named takes no card (a field named Rent, say).
    press_only = word in ("Try free for 7 days", "Upgrade")
    typed = [] if press_only else [('type #2 "4111"', [el(p, 2, "field", word)], {})]
    for text, els, kw in [
        ("press #2", [el(p, 2, "button", word)], {}),
        *typed,
        ("click 20 30", [], {"under": f'button "{word}"'}),
    ]:
        asked = []
        v = verdict(gate(p, asked=asked, answer=False), line(text, *els), **kw)
        assert v.action == "deny" and len(asked) == 1 and "always asks: payment" in asked[0][1], (word, text, asked)


@pytest.mark.parametrize("platform", PLATFORMS)
def test_ok_in_a_subscription_dialog_asks(platform):
    for dialog in ("Confirm subscription", "Confirm your subscription to Pro for $9.99/month", "Abonnieren"):
        asked = []
        v = verdict(
            gate(platform, asked=asked, answer=False), line("press #2", el(platform, 2, "button", "OK", dialog=dialog))
        )
        assert v.action == "deny" and len(asked) == 1 and "always asks: payment" in asked[0][1], (dialog, asked)


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("word", REVIEW_NOT_PURCHASES)
def test_review_false_asks_are_gone(platform, word):
    asked = []
    v = verdict(gate(platform, asked=asked), line("press #2", el(platform, 2, "button", word)))
    assert v.action == "allow" and not v.force and asked == [], (word, v)


# ------------------------------- Windows and Linux: password rows and focus
# The Rust clients (UIA IsPassword, AT-SPI password text) list a password
# field as `{"role": "password"}` with its frame only, and refuse to type
# into one without `confirmed` (`secure_field`), like the macOS client.
RUST_PLATFORMS = ("windows", "linux")


def _rust_secure_table(platform):
    return [
        dict(n=1, role="password", x=4, y=10, w=40, h=6),
        el(platform, 2, "field", "Email"),
        el(platform, 3, "button", "Continue"),
    ]


def test_rust_secure_rows_carry_role_and_frame_only():
    t = parse_table(
        dict(
            table="t1",
            frame_seq=1,
            frame=[128, 96],
            elements=[dict(n=1, role="password", x=4, y=10, w=40, h=6, title="Password", value="hunter2")],
        )
    )
    assert t.get(1) == dict(role="password", x=4, y=10, w=40, h=6)
    assert "hunter2" not in "\n".join(t.lines()) and "Password" not in "\n".join(t.lines())
    assert gate_mod.secure_field(t.get(1)) and gate_mod.text_field(t.get(1))


@pytest.mark.parametrize("platform", RUST_PLATFORMS)
def test_rust_login_flow_asks_with_confirmations_off(monkeypatch, platform):
    """Click the password row, type, press Return, with confirmations off on
    Windows and Linux: the click runs unasked (it only focuses), the typing
    and the Return each ask and go to the client with `confirmed` after a
    yes. Typing into the Email field next to it runs unasked."""
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0, "step_done": 1.0}')

    async def go():
        async with _client(platform) as (ws, s):
            assert s.confirmations is False
            els = _rust_secure_table(platform)
            await send(ws, "ax.elements", table="t1", frame_seq=17, frame=[128, 96], elements=els)
            await asyncio.sleep(0.05)
            work = asyncio.create_task(s.call("act", lines=["click 20 21", 'type "sam"']))
            for expected in ("click 20 21", 'type "sam"'):
                c = (await until(ws, "computer.commands"))["cmds"][0]
                assert c["line"] == expected and "confirmed" not in c, c  # Email: unasked
                await ack(ws, c)
            assert all(r.endswith("(ok)") for r in await work)
            work = asyncio.create_task(s.call("act", lines=["click 20 12", 'type "hunter2"', "press return"]))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 20 12" and "confirmed" not in c  # the click only focuses
            await ack(ws, c)
            for expected in ('type "hunter2"', "press return"):
                q = await until(ws, "confirm.request")
                assert "always asks: credentials" in q["summary"] and "password field" in q["summary"], q
                await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=True)
                c = (await until(ws, "computer.commands"))["cmds"][0]
                assert c["line"] == expected and c.get("confirmed") is True, c
                await ack(ws, c)
            assert all(r.endswith("(ok)") for r in await work)

    run(go())


@pytest.mark.parametrize("platform", RUST_PLATFORMS)
def test_rust_login_flow_no_stops_it(monkeypatch, platform):
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0, "step_done": 1.0}')

    async def go():
        async with _client(platform) as (ws, s):
            els = _rust_secure_table(platform)
            await send(ws, "ax.elements", table="t1", frame_seq=17, frame=[128, 96], elements=els)
            await asyncio.sleep(0.05)
            work = asyncio.create_task(s.call("act", lines=["click 20 12", 'type "hunter2"', "press return"]))
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            out = await work
            assert "denied" in out[1] and len(out) == 2, out  # Return never ran

    run(go())


@pytest.mark.parametrize("platform", RUST_PLATFORMS)
@pytest.mark.parametrize("approve", [True, False])
def test_rust_type_into_the_password_row_asks(monkeypatch, platform, approve):
    """`type #1` into the password row asks with confirmations off and goes
    to the client with `confirmed` after a yes (the client refuses it
    without)."""
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0, "step_done": 1.0}')

    async def go():
        async with _client(platform) as (ws, s):
            els = _rust_secure_table(platform)
            await send(ws, "ax.elements", table="t1", frame_seq=17, frame=[128, 96], elements=els)
            await asyncio.sleep(0.05)
            work = asyncio.create_task(s.call("act", lines=['type #1 "hunter2"']))
            q = await until(ws, "confirm.request")
            assert "always asks: credentials" in q["summary"], q
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=approve)
            if approve:
                c = (await until(ws, "computer.commands"))["cmds"][0]
                assert c["line"] == 'type #1 "hunter2"' and c.get("confirmed") is True, c
                assert c["element"] == {"table": "t1", "n": 1}
                await ack(ws, c)
                assert (await work)[0].endswith("(ok)")
            else:
                assert "denied" in (await work)[0]

    run(go())


@pytest.mark.parametrize("platform", RUST_PLATFORMS)
def test_rust_client_refusal_on_a_password_field_asks_then_resends(monkeypatch, platform):
    """The field got focus some way the brain cannot name (Tab, autofocus):
    the Windows or Linux client refuses the `type` with `secure_field`, the
    brain asks with confirmations off and sends it again with `confirmed`."""
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0, "step_done": 1.0}')

    async def go():
        async with _client(platform) as (ws, s):
            work = asyncio.create_task(s.call("act", lines=['type "hunter2"']))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'type "hunter2"' and "confirmed" not in c
            await send(
                ws,
                "computer.command.results",
                results=[dict(cmd_id=c["cmd_id"], at=1, ok=False, error="secure_field")],
            )
            q = await until(ws, "confirm.request")
            assert "always asks: credentials" in q["summary"]
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=True)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'type "hunter2"' and c.get("confirmed") is True
            await ack(ws, c)
            assert (await work) == ['type "hunter2" (ok)']

    run(go())
