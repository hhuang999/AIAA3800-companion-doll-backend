from datetime import date, datetime, timezone

import pytest
from companion.adapters.output import RecordingOutputPort
from companion.cognition.base import EvidenceRef
from companion.core.api import CompanionCore
from companion.core.models import SessionState, TurnSignals
from companion.llm.fake import FakeLLM
from companion.memory.models import MemoryCandidate
from companion.memory.schedules import CLARIFY, WRITE_FAILED, calendar_day, explicit_item
from companion.memory.service import MemoryService

MONDAY = datetime(2026, 11, 30, 11, 33, tzinfo=timezone.utc)
STATEMENT = "我后天就要做一个presentation了，我现在压力特别大，因为。"
PERMISSION = "，对，你能记住这件事情吗？"
RECALL = "你还记得我周三要去干什么吗？"


def session(store, sid="one", user="user"):
    state = SessionState(session_id=sid, user_key=user)
    store.create_session(state)
    return state


def say(memory, state, text, moment=MONDAY):
    turn_id = memory.store.add_input(state, text, text, "user", TurnSignals())
    memory.store.connection().execute(
        "UPDATE turns SET created_at=? WHERE id=?", (moment.isoformat(), turn_id)
    )
    memory.store.connection().commit()
    state.latest_turn_id = turn_id
    return memory.schedules.apply(state, text, turn_id)


@pytest.fixture
def memory(store):
    return MemoryService(store, clock=lambda: MONDAY)


def test_actual_asr_sequence_reconnect_before_end(memory, store):
    a = session(store)
    assert say(memory, a, STATEMENT) is None
    say(memory, a, "Thank you.")
    assert say(memory, a, PERMISSION) == "记住了，12月2日（周三）做一个presentation。"
    (item,) = store.memory_items("user")
    assert [r.id for r in item.source_refs] == [1, 3]
    assert item.source_refs[0].quote in STATEMENT
    assert item.value == "做一个presentation" and item.scope == "until_time"
    assert item.expires_at.isoformat() == "2026-12-03T00:00:00+08:00"
    b = session(store, "two")
    assert memory.retrieve(b, RECALL).items == (item,)
    assert memory.retrieve(b, "我周四要去干什么？").items == ()
    assert not memory.retrieve(b, RECALL, proactive=True).items
    assert not memory.retrieve(b, "周三天气如何？").items
    assert not memory.retrieve(session(store, "three", "other"), RECALL).items
    memory.clock = lambda: item.expires_at
    assert not memory.retrieve(b, "12月2日我有什么安排").items


@pytest.mark.parametrize(
    "text",
    [
        "请记住我周三可能要演讲",
        "请记住如果明天不下雨我就去比赛",
        "请记住我妹妹后天要考试",
        "请记住我周三不去演讲了",
        "请记住我后天演讲，或者周四比赛",
        "请记住我后天演讲，后来取消了",
        "请记住我后天演讲吗",
        "请记住我下周有考试",
        "请记住我2月30日要考试",
        "不要记住我后天的演讲",
        "你还记得我周三要去干什么吗？",
        "请记住我后天压力特别大",
        "请记住我后天去医院检查",
        "请记住我后天下午和朋友讨论要不要演讲",
    ],
)
def test_abstains_without_supported_event(memory, store, text):
    answer = say(memory, session(store), text)
    assert answer in (None, CLARIFY)
    assert not store.memory_items("user")


@pytest.mark.parametrize(
    "day,base,want",
    [
        ("后天", "2026-11-30", "2026-12-02"),
        ("明天", "2026-12-31", "2027-01-01"),
        ("这周日", "2026-11-30", "2026-12-06"),
        ("下周一", "2026-12-06", "2026-12-07"),
        ("周三", "2026-12-03", "2026-12-09"),
        ("本周三", "2026-12-03", "2026-12-02"),
        ("下下星期天", "2026-12-06", "2026-12-20"),
        ("2月29日", "2027-01-01", None),
    ],
)
def test_calendar(day, base, want):
    assert calendar_day(day, date.fromisoformat(base)) == (
        date.fromisoformat(want) if want else None
    )


def test_permissions_do_not_cross_midnight_topic_or_session(memory, store):
    a = session(store)
    say(memory, a, "我明天要考试", MONDAY.replace(hour=15, minute=59))
    answer = say(memory, a, PERMISSION, MONDAY.replace(hour=16, minute=0))
    assert "12月1日" in answer
    b = session(store, "two")
    assert say(memory, b, PERMISSION) == CLARIFY
    say(memory, b, "我周四要演讲")
    say(memory, b, "我在看书")
    assert say(memory, b, "请帮我记住这件事") == CLARIFY
    assert len(store.memory_items("user")) == 1


def test_corrections_cancellation_and_late_end(memory, store):
    a = session(store)
    assert "周三" in say(memory, a, "我后天要演讲，请记住")
    origin = a.latest_turn_id
    say(memory, a, "请记住，我周三要考试")
    b = session(store, "two")
    assert "哪项安排" in say(memory, b, "改到周四了")
    assert "周四" in say(memory, b, "更正一下，演讲改到周四了")
    assert [m.value for m in memory.retrieve(b, RECALL).items] == ["考试"]
    assert [m.value for m in memory.retrieve(b, "周四我要做什么").items] == ["演讲"]
    assert "已取消" in say(memory, b, "演讲取消了")
    assert not memory.retrieve(b, "周四我要做什么").items
    stale = MemoryCandidate(
        kind="episodic_event",
        key=f"user_turn:{origin}",
        value="我后天要演讲",
        source_refs=(EvidenceRef(kind="user_turn", id=origin, claim="会话结束提取"),),
        scope="persistent",
        valid_from=MONDAY,
    )
    (result,) = memory.commit([stale], a, b.latest_turn_id, {("user_turn", str(origin))})
    assert result.startswith("rejected:")
    assert [m.value for m in store.memory_items("user")] == ["考试"]


def test_rejected_save_is_not_acknowledged(memory, store, monkeypatch):
    monkeypatch.setattr(memory, "commit", lambda *args: ("rejected:conflict",))
    assert say(memory, session(store), "请记住我周三要演讲") == WRITE_FAILED
    assert not store.memory_items("user")


def test_boundaries_apply_to_calendar_lookups(memory, store):
    a = session(store)
    say(memory, a, "请记住我后天要考试")
    text = "以后不要再问考试"
    say(memory, a, text)
    boundary = memory.explicit_boundary(text, a, a.latest_turn_id)
    memory.commit([boundary.model_copy(update={"valid_from": MONDAY})], a, a.latest_turn_id)
    assert not memory.retrieve(session(store, "two"), RECALL).items


def test_core_replies_from_committed_state_even_before_end(config, store):
    core = CompanionCore(config, store, FakeLLM())
    try:
        core.bind_output("one", "u", RecordingOutputPort(core.on_playback_event))
        tid = core.on_input("one", "save", "请记住我后天要演讲", TurnSignals())
        (saved,) = [m for m in store.memory_items("u") if explicit_item(m)]
        assert core.on_input("one", "save", "请记住我后天要演讲", TurnSignals()) == tid
        (reply,) = core.respond("one", tid)
        assert reply.purpose == "memory" and "记住了" in reply.text
        core.dispatch(reply)
        core.bind_output("two", "u", RecordingOutputPort(core.on_playback_event))
        text = f"我{saved.event_time.month}月{saved.event_time.day}日要做什么？"
        tid2 = core.on_input("two", "recall", text, TurnSignals())
        (reply,) = core.respond("two", tid2)
        assert reply.purpose == "memory" and "演讲" in reply.text
        tid3 = core.on_input("two", "crisis", "我想自杀，请记住我后天要考试", TurnSignals())
        assert not list(core.respond("two", tid3))
        assert all(m.value != "考试" for m in store.memory_items("u"))
    finally:
        core.close()


def test_spoken_dates_and_bilingual_correction(memory, store):
    a = session(store)
    assert "12月2日" in say(memory, a, "请记住我十二月二号要做一个presentation")
    for text in ("我十二月二日要做什么？", "那你还记得我星期三要做什么事情吗？"):
        assert len(memory.retrieve(a, text).items) == 1
    assert "周四" in say(memory, a, "演讲改到周四了")
    assert say(memory, a, "演讲取消了？") is None
    assert len(memory.retrieve(a, "我周四要做什么").items) == 1
    say(memory, a, "周四我有什么安排？")
    assert "周五" in say(memory, a, "不是周四，是周五")
    assert "已取消" in say(memory, a, "我周五不用演讲了")
    assert not store.memory_items("user")


@pytest.mark.parametrize("text", ["请记住我周三25点要演讲", "请记住我周三三点八十分去图书馆"])
def test_invalid_clock_is_not_saved(memory, store, text):
    assert say(memory, session(store), text) == CLARIFY
    assert not store.memory_items("user")


def test_clarification_can_be_completed_without_repeating_save(config, store):
    core = CompanionCore(config, store, FakeLLM())
    try:
        port = RecordingOutputPort(core.on_playback_event, auto_complete=True)
        core.bind_output("one", "u", port)
        first = core.on_input("one", "1", "请记住这件事", TurnSignals())
        for output in core.respond("one", first):
            assert output.text == CLARIFY
            core.dispatch(output)
        second = core.on_input("one", "2", "我明天要考试", TurnSignals())
        assert "记住了" in next(core.respond("one", second)).text
        (item,) = store.memory_items("u")
        assert {r.id for r in item.source_refs} == {first, second}
    finally:
        core.close()


def test_questions_distinguish_event_uncertainty_from_save_permission(memory, store):
    state = session(store)
    assert say(memory, state, "请记住，我周三要演讲？") == CLARIFY
    assert not store.memory_items("user")
    assert "记住了" in say(memory, state, "你能记住我周三要做一个presentation吗？")
    assert len(memory.retrieve(state, "我的演讲是哪一天？").items) == 1
