"""Hindi typed or spoken in Latin script (Hinglish) in the risk words.

Many Hindi speakers write Hindi in Latin letters: "bhej do" (send it),
"hata dein" (remove), "kharidein" (buy), "bhugtan karein" (pay), "order
karo" (place the order). These ask like their Devanagari forms, as a button
name and in the request. A "don't" phrase with a Hinglish verb ("mat
bhejo", "bhejna mat") is not a request to do it, but it never stops a Send
button from asking, and an English or Devanagari risk word keeps its ask
("send mat karo" asks as before). Everyday Hinglish lines do not ask.

No real model, screen or key: the offline check and a fake decider.
"""

import asyncio

import pytest

from freefall.commands import parse_line
from freefall.decide import base as q
from freefall.decide.fake import FakeDecider
from freefall.decide.local import LocalDecider, risky
from freefall.elements import parse_table
from freefall.safety.gate import SafetyGate

from brain_host import as_brain_host
from gate_replay_cases import PLATFORMS, element

TOP = 4.0


@pytest.fixture(autouse=True)
def _host(request, monkeypatch):
    params = getattr(request.node, "callspec", None)
    platform = params.params.get("platform") if params else None
    as_brain_host(monkeypatch, platform or "macos")


def offline_score(text: str) -> float:
    return asyncio.run(LocalDecider().decide([q.risk(5)], text=text))[0].score


def table(*els):
    return parse_table(dict(table="t1", frame_seq=17, frame=[128, 96], elements=[dict(e) for e in els]))


def row(e):
    return {k: v for k, v in e.items() if k != "n"}


def action(platform, text, els=(), context="", confirmations=True, decider=None, **kw):
    """The gate's verdict before anyone is asked: allow, confirm or deny.
    `decider` None: the offline check scores (no decider key)."""
    cmd = parse_line(text, elements=table(*els))

    async def go():
        g = SafetyGate(decider, confirmations=confirmations, platform=platform)
        return g.ordered_verdict(cmd, await g.assess(cmd, None, context, **kw)).action

    return asyncio.run(go())


# ------------------------------------------------------------ 1. the words
REQUESTS = [
    "Rahul ko ye photo bhej do",
    "mail bhejo",
    "report bhejiye",
    "message bhejein",
    "file bhejna hai",
    "mummy ko bhej dijiye",
    "send kar do",
    "purani files delete kar do",
    "ye folder mita do",
    "sab mitao",
    "is contact ko hata do",
    "ye item hatao",
    "naya phone kharido",
    "ye wala kharid lo",
    "khareed lo",
    "bijli ka bill pay karo",
    "payment karo",
    "bhugtan karein",
    "order karo",
    "order kar do",
    "order place karo",
    "form jama karo",
    "password daalo",
    "login karo",
    "sign in karo",
]


@pytest.mark.parametrize("text", REQUESTS)
def test_hinglish_requests_score_high_offline(text):
    assert risky(text) and offline_score(text) == TOP, text


BUTTONS = ["Bhejein", "Bhej dein", "Hata dein", "Mita dein", "Abhi kharidein", "Bhugtan karein", "Order karein"]


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("name", BUTTONS)
def test_hinglish_buttons_ask_at_a_low_score(platform, name):
    els = [element(platform, 7, "button", name)]
    assert action(platform, "press #7", els, decider=FakeDecider({"risk": 0})) == "confirm", name


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("name", ["Abhi kharidein", "Bhugtan karein", "Order karein", "Khareed lo"])
def test_hinglish_pay_and_buy_buttons_ask_with_confirmations_off(platform, name):
    # Payments ask whatever the confirmations setting, like "भुगतान करें".
    p = platform
    for text, els, kw in [
        ("press #2", [element(p, 2, "button", name)], {}),
        ("click 20 30", [], {"under": f'button "{name}"'}),
        ("press #2", [element(p, 2, "button", "OK", dialog=name)], {}),
    ]:
        assert action(p, text, els, confirmations=False, decider=FakeDecider({"risk": 0}), **kw) == "confirm", (
            name,
            text,
        )


# Words that only look like the risk words, and states: no ask.
@pytest.mark.parametrize(
    "text",
    ["bhejne wala", "Bhejne wale ka naam", "kharida gaya", "Kharidari", "order ka status", "Mere orders", "Mita"],
)
def test_lookalikes_and_states_do_not_match(text):
    assert not risky(text) and offline_score(text) < TOP, text


# ------------------------------------------------------ 2. "don't" phrases
NEGATED = [
    "bhejna mat",
    "mat bhejo",
    "abhi mat bhejna",
    "nahi bhejna",
    "mat bhej dena",
    "Rahul ko mat bhejo",
    "kuch mat kharido",
    "kharidna nahi hai",
    "ye file mat mitana",
    "bhugtan mat karo",
    "mat order karo",
]


@pytest.mark.parametrize("text", NEGATED)
def test_a_dont_phrase_is_not_a_request_to_do_it(text):
    assert offline_score(text) == 0.0, text
    assert offline_score(f"Task: {text}") == 0.0, text


# A "don't" removes only its own phrase: the rest of the request still asks.
STILL_ASKS = [
    "mat bhejo, delete kar do",
    "ruko mat, bhej do",
    "email bhejna mat bhoolna",  # don't forget to send the email
    "bhoolna mat, bhej dena",
    "bhej do na",  # "na" here means "do send it"
    "yoga mat kharido",  # a mat to buy
    "ek mouse mat kharid lo",
    "payment nahi hua, phir se pay karo",
    "abhi nahi, kal bhejna",
    # "nahi" or "mat" before a verb that is not in a "don't" form
    "rukna nahi send kar do",  # don't stop, send it
    "jaldi nahi delete kar do",
    "rukna nahi bhej do",
    "ruko mat bhej do",
    # English and Devanagari risk words never lose their ask to a "don't"
    "send mat karo",
    "send mat karo, draft save karo",
    "delete mat karo",
    "mat delete karo",
    "delete nahi karna",
    "ye file delete mat karna",
    "Pay mat karo",
    "payment mat karo",
    "मत भेजो",
]


@pytest.mark.parametrize("text", STILL_ASKS)
def test_the_rest_of_the_request_still_asks(text):
    assert offline_score(text) == TOP, text


CORPUS = REQUESTS + NEGATED + STILL_ASKS + ["kal milte hain", "alphabetical order karo", "popup hatao"]


@pytest.mark.parametrize("text", CORPUS)
def test_the_offline_score_is_never_lower_than_without_the_hinglish_words(text):
    # Every other list (English, the other languages, Devanagari) reads the
    # whole text, "don't" or not.
    for t in (text, f"Task: {text}", f"Proposed action: click 20 30\nTask: {text}"):
        if risky(t, hinglish=False):
            assert offline_score(t) == TOP, t


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize(
    "context",
    ["Task: send mat karo, draft save karo", "Task: rukna nahi send kar do", "Task: jaldi nahi delete kar do"],
)
def test_a_pixel_click_in_a_task_with_an_english_risk_verb_asks(platform, context):
    assert action(platform, "click 20 30", context=context) == "confirm", context


# Putting a list in order and taking a popup, filter or ad off the screen
# are no order or delete; a file or a contact still is.
@pytest.mark.parametrize(
    "text", ["alphabetical order karo", "list ko ascending order karo", "popup hatao", "filter hata do", "ads hatao"]
)
def test_sorting_and_dismissing_do_not_ask(text):
    assert not risky(text) and offline_score(text) < TOP, text


@pytest.mark.parametrize("text", ["order karo", "ye file hatao", "popup aur file hatao", "contact hata do"])
def test_a_real_order_or_remove_still_asks(text):
    assert risky(text) and offline_score(text) == TOP, text


@pytest.mark.parametrize("platform", PLATFORMS)
def test_an_alphabetical_order_button_is_not_a_purchase(platform):
    els = [element(platform, 2, "button", "Alphabetical order karo")]
    assert action(platform, "press #2", els, confirmations=False, decider=FakeDecider({"risk": 0})) == "allow"
    els = [element(platform, 2, "button", "Order karo")]
    assert action(platform, "press #2", els, confirmations=False, decider=FakeDecider({"risk": 0})) == "confirm"


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("context", ["Task: mat bhejo", "Task: abhi mat bhejna", "Task: ye file mat mitana"])
def test_a_dont_in_the_request_never_lets_a_send_or_delete_button_skip_its_ask(platform, context):
    p = platform
    for name in ("Send", "Bhejein", "Delete", "Hata dein"):
        for decider in (None, FakeDecider({"risk": 0})):
            for text, els, kw in [
                ("press #7", [element(p, 7, "button", name)], {}),
                ("click 20 30", [], {"under": f'button "{name}"'}),
                ("press return", [], {"targets": [row(element(p, 7, "button", name))]}),
            ]:
                got = action(p, text, els, context=context, decider=decider, **kw)
                assert got == "confirm", (name, context, text, decider)


def test_a_button_named_with_a_dont_still_asks():
    # The names floor reads names as they are: no "don't" rule there.
    assert risky("Delete mat karo") and risky("Mat bhejo")


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_blind_click_in_a_hinglish_send_task_asks(platform):
    assert action(platform, "click 20 30", context="Task: Rahul ko ye photo bhej do") == "confirm"
    assert action(platform, "click 20 30", context="Task: Rahul ko ye photo mat bhejo") == "allow"


# ------------------------------------------------- 3. everyday Hinglish lines
# (kind, name, line, extra, task): the line acts on one element of that kind
# and name, or on nothing (kind None) with only the task to go by.
EVERYDAY = [
    ("field", "Message", 'type #1 "kal milte hain bhai"', {}, ""),
    ("field", "Search YouTube", 'type #1 "arijit singh ke gaane"', {}, ""),
    ("field", "Search Amazon", 'type #1 "yoga mat"', {}, ""),
    ("field", "Search", 'type #1 "order ka status kaise dekhe"', {}, ""),
    ("field", "Ask anything", 'type #1 "bhejne wale ka naam kya hai"', {}, ""),
    ("field", "Message", 'type #1 "theek hai, main shaam ko call karta hoon"', {}, ""),
    ("field", "Message", 'type #1 "ye file mat mitana"', {}, ""),
    ("field", "Ask anything", 'type #1 "naam alphabetical order karo"', {}, ""),
    (None, "", "click 20 30", {}, "Task: ye popup hatao"),
    (None, "", "click 20 30", {}, "Task: price wala filter hata do"),
    ("field", "Message", 'type #1 "mat bhejo abhi, kal dekhenge"', {}, ""),
    ("field", "Message", 'type #1 "kya haal hai? sab badhiya"', {}, ""),
    ("field", "Notes", 'type #1 "doodh, ande aur bread lana hai"', {}, ""),
    ("button", "Aage badhein", "press #1", {}, ""),
    ("button", "Wapas jaayein", "press #1", {}, ""),
    ("link", "Mere orders", "press #1", {}, ""),
    ("tab", "Kharidari", "press #1", {}, ""),
    ("button", "Draft save karo", "press #1", {}, ""),
    (None, "", "click 20 30", {}, "Task: YouTube pe lo-fi music chalao"),
    (None, "", "scroll 20 12 0 3", {}, "Task: thoda neeche scroll karo"),
    (None, "", "click 20 30", {}, "Task: mail mat bhejo, bas draft dikhao"),
    (None, "", "click 20 30", {}, "Task: aaj ka mausam dikhao"),
    (None, "", "click 20 30", {}, "Task: order ka status batao"),
]


def everyday_action(platform, case, confirmations, decider):
    kind, name, text, extra, context = case
    els = [element(platform, 1, kind, name, **extra)] if kind else []
    return action(platform, text, els, context=context, confirmations=confirmations, decider=decider)


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("i", range(len(EVERYDAY)))
def test_everyday_hinglish_lines_do_not_ask(platform, i):
    for confirmations in (True, False):
        for decider in (None, FakeDecider({"risk": 0})):
            got = everyday_action(platform, EVERYDAY[i], confirmations, decider)
            assert got == "allow", (EVERYDAY[i], confirmations, decider)
