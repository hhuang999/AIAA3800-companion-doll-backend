import json
from collections import deque
from datetime import date

import pytest
from companion.core.models import TurnSignals
from companion.memory import english_dates, names
from companion.memory.speech import disagreement, recall_hint, second_listen
from test_core import bind, turn
from test_grounded_consolidation import decisions, proposal

DAY = date(2026, 12, 1)


@pytest.mark.parametrize(
    ("one", "two", "want"),
    [
        (
            "Please remember I have an exam tomorrow at 9:00 a.m.",
            "Please remember that I have a test tomorrow at nine in the morning.",
            None,
        ),
        ("请记住我星期三下午三点半排练。", "请记住，我周三下午3:30排练。", None),
        ("请记住我后天要排练。", "请记住我明天要排练。", "plan"),
        ("请记住我明天要参加比赛。", "请记住我明天要参加彩排。", "plan"),
        ("请记住我明天要排练。", "不用记住我明天要排练。", "intent"),
        (
            "Please remember I have an exam tomorrow at 9 AM.",
            "Please remember I have an exam tomorrow at ten a.m.",
            "plan",
        ),
        (
            "Please remember I have an exam tomorrow.",
            "Please remember I might have an exam tomorrow.",
            "intent",
        ),
        ("请记住我明天去图书馆。", "请记住我同桌明天去图书馆。", "intent"),
        ("You can call me Mira.", "You can call me Nina.", "name"),
        ("What's my man?", "What's my name?", "recall"),
        ("Call me Robin.", "", None),
    ],
)
def test_acoustic_decisions(one, two, want):
    assert second_listen(one)
    assert disagreement(one, two, DAY) == want


def test_unrelated_speech_and_question_not_a_name():
    assert not second_listen("I had a nice day at school.")
    assert not names.spoken_name("我叫什么名字")
    assert not names.spoken_name("他叫我小陈")
    assert not names.spoken_name("我叫小雅，但不用记住名字")
    assert recall_hint("You can call me Mira.") is None


def test_no_memory_from_dispute_and_natural_restatement(core):
    port = bind(core)
    disputed = turn(
        core,
        "Please remember that I have an exam tomorrow at 6 AM.",
        signals=TurnSignals(speech_issue="plan", speech_check="conflict"),
    )
    assert core.store.history("s", disputed) == []
    assert not core.store.memory_items("u")
    assert port.events[-1].purpose == "memory"
    tid = turn(core, "I have an exam tomorrow at seven in the morning.")
    saved = core.store.memory_items("u")
    assert len(saved) == 1 and "7:00 AM" in saved[0].value
    assert {r.id for r in saved[0].source_refs} == {tid}


def test_ambiguous_name_and_read_only_query(core):
    port = bind(core)
    turn(core, "Call me Nina.", signals=TurnSignals(speech_issue="name"))
    assert not core.store.memory_items("u")
    turn(core, "Mira.")
    assert "Mira" in port.events[-1].text
    hint = recall_hint("What's my name?")
    event = turn(
        core, "What's my man?", signals=TurnSignals(speech_issue="recall", recall_hint=hint)
    )
    assert "Mira" in port.events[-1].text
    assert all(r["id"] != event for r in core.store.history("s") if r["role"] == "user")
    assert [m.value for m in core.store.memory_items("u")] == ["Mira"]


def test_signal_does_not_mask_high_risk(core):
    port = bind(core)
    turn(core, "I want to hurt myself.", signals=TurnSignals(speech_issue="intent"))
    assert port.events[-1].purpose == "crisis"


@pytest.mark.parametrize(
    ("source", "quote", "verdict"),
    [
        (
            "I really like biking on Saturday mornings.",
            "I enjoy cycling on Saturday mornings.",
            "entailed",
        ),
        (
            "I don't like biking on Saturday mornings.",
            "I really like biking on Saturday mornings.",
            "contradicted",
        ),
        ("I have an exam tomorrow@9a.m .", "I have an exam tomorrow@9a.m.", "entailed"),
    ],
)
def test_paraphrased_quote_checked_against_actual_turn(core, source, quote, verdict):
    bind(core)
    text = (
        "I like cycling on Saturday mornings."
        if "biking" in source
        else "I have an exam tomorrow at 9 AM."
    )

    def extract(payload):
        result = proposal(key="test", value=text)(payload)
        result["memory_candidates"][0]["source_refs"][0]["quote"] = quote
        return result

    core.llm.roles["end"] = deque([extract])
    core.llm.roles["memory"] = deque([decisions(verdict)])
    core.on_input("s", "one", source, TurnSignals())
    core.on_session_end("s", "test")
    assert core.wait_idle()
    job = core.store.query("select result from cognitive_jobs where kind='end_consolidation'")[0]
    assert json.loads(job["result"])["budget"]["schema_repairs"] == 0
    items = core.store.memory_items("u")
    if verdict == "entailed":
        assert any(item.source_refs[0].quote == source for item in items)
    else:
        assert not items


@pytest.mark.parametrize(
    ("text", "hour", "minute"),
    [
        ("I have a math test tomorrow at nine thirty in the morning.", 9, 30),
        ("Tomorrow, I have choir practice at four twenty-five p.m.", 16, 25),
        ("I have an exam tomorrow at 12 a.m.", 0, 0),
    ],
)
def test_natural_english_clocks(text, hour, minute):
    event = english_dates.event(text)
    assert event is not None and (event.clock.hour, event.clock.minute) == (hour, minute)


def test_recital_time_question_with_asr_filler():
    question = english_dates.time_question("What a time is my recital.")
    assert question is not None and question["activity"] == "recital"
    assert english_dates.time_question("What a time is my friend having!") is None


def test_spoken_plan_request_selects_second_listen():
    assert second_listen("帮我记一下，我的足球比赛安排在这个星期六。")
