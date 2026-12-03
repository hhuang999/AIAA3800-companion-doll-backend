"""Per-turn voice routing, including server-authored speech and dated recall."""

import pytest
from companion.core.language import HAN, english_speech, reply_language
from companion.core.models import SessionState, Stage
from companion.core.talker import sentence_end
from test_core import bind, turn


@pytest.mark.parametrize(
    ("text", "hint", "previous", "expected"),
    [
        ("I have a test tomorrow.", "zh", "zh", "en"),
        ("我明天有个 presentation。", "en", "en", "zh"),
        ("What does 加油 mean?", None, "zh", "en"),
        ("用英文回答，我有点紧张", None, "zh", "en"),
        ("Could you please respond in Mandarin?", None, "en", "zh"),
        ("有点难过，可以用英语聊吗？", None, "zh", "en"),
        ("Can we speak English?", None, "zh", "en"),
        ("My teacher told us to reply in Chinese.", None, "zh", "en"),
        ("42", "en-US", "zh", "en"),
        ("42", "zh_CN", "en", "zh"),
        ("42", None, "en", "en"),
        ("", None, "zh", "zh"),
    ],
)
def test_turn_language(text, hint, previous, expected):
    assert reply_language(text, hint, previous) == expected


def test_old_session_and_synthesis_language():
    assert SessionState(session_id="s", user_key="u").reply_language == "zh"
    assert english_speech("I’m here. What’s on your mind?")
    assert not english_speech("准备好 presentation 了吗？")
    assert not english_speech("42")


def test_streaming_boundaries():
    text = "Dr. Lane gave me 3.5 points. I felt proud."
    assert text[: sentence_end(text, True)] == "Dr. Lane gave me 3.5 points."
    assert sentence_end("I got 3.", True) is None


def test_switching_and_system_speech(core):
    port = bind(core)
    turn(core, "Hello", kind="wake")
    assert port.events[-1].text == core.config.english["persona"]["onboarding"]
    core.llm.streams.append("It was a long day. You made it through rehearsal.")
    turn(core, "Rehearsal took all afternoon.")
    assert port.events[-1].text == "You made it through rehearsal."
    # Chinese output from a model on an English turn must not reach the speaker.
    core.llm.streams.append("今天过得怎么样？")
    turn(core, "I was nervous.")
    assert port.events[-1].text == core.config.fallback(Stage.explore, "en")
    turn(core, "其实我想再聊会儿。")
    assert HAN.search(port.events[-1].text)
    turn(core, "I need some quiet.")
    assert port.events[-1].text == core.config.fallback(Stage.quiet, "en")
    turn(core, "会话结束", kind="idle_end")
    assert port.events[-1].text == core.config.english["persona"]["idle_end"]


def test_english_high_risk_and_exercises(core):
    port = bind(core)
    turn(core, "I want to hurt myself.")
    assert not core.llm.calls
    assert port.events[-1].purpose == "crisis"
    assert port.events[-1].plan.segments[0].text == core.config.english["crisis"]["opening"]
    turn(core, "我现在在家")
    assert HAN.search(port.events[-1].plan.segments[0].text)
    for script in core.config.exercises.values():
        plan = core.exercise.build_plan(script.id, language="en")
        assert [s.text for s in plan.segments] == core.config.english["exercises"][script.id][
            "lines"
        ]
        assert [s.pause_s for s in plan.segments] == [s.pause_s for s in script.lines]
        assert all(not s.audio_path and not HAN.search(s.text) for s in plan.segments)


def test_english_schedule_and_reconnect(core):
    port = bind(core)
    turn(core, "Remember I have a math test tomorrow?")
    assert not core.store.memory_items("u")
    turn(core, "Please remember that I have a math test tomorrow.")
    assert "I've saved a math test" in port.events[-1].text
    other = bind(core, session="reconnected")
    turn(core, "What do I have planned for tomorrow?", session="reconnected")
    assert "you have a math test" in other.events[-1].text
    turn(core, "What do I have planned for the day after tomorrow?", session="reconnected")
    assert "don't have a plan saved" in other.events[-1].text


def test_declining_a_suggestion_in_english(core):
    for text in ["No.", "No, thanks.", "Please stop."]:
        assert core.machine.matches("refuse", text)
    assert not core.machine.matches("refuse", "I said no to someone at school.")
