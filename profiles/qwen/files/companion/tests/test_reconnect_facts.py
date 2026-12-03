import pytest
from companion.cognition.models import Consolidation
from companion.core.models import Stage
from companion.memory import english_dates, names
from test_core import bind, turn


def test_combined_introduction_then_timed_detail_survives_reconnect(core):
    first = bind(core)
    tid = turn(core, "You can call me Sam, and tomorrow I will have an exam. Do you remember?")
    assert first.events[-1].purpose == "memory"
    original = next(m for m in core.store.memory_items("u") if m.key.startswith("schedule:"))
    next_tid = turn(core, "You can call me Sam, and I have an exam tomorrow@9a.m .")
    assert "9:00 AM" in first.events[-1].text
    active = core.store.memory_items("u")
    (plan,) = [m for m in active if m.key.startswith("schedule:")]
    assert plan.supersedes_id == original.memory_id and plan.version == 2
    assert plan.key == f"schedule:{tid}" and plan.event_time.hour == 9
    assert {r.id for r in plan.source_refs} == {original.memory_id, next_tid}
    assert [m.value for m in active if m.key == "nickname"] == ["Sam"]
    other_session = bind(core, "new", "u")
    for question, term in [
        ("What's my name?", "Sam"),
        ("What time is my exam?", "9:00 AM"),
        ("Do you remember what time my exam is?", "9:00 AM"),
        ("What do I have tomorrow?", "9:00 AM"),
    ]:
        turn(core, question, "new")
        assert (
            other_session.events[-1].purpose == "memory" and term in other_session.events[-1].text
        )
    independent = bind(core, "other", "another-user")
    turn(core, "What time is my exam?", "other")
    assert "9:00" not in independent.events[-1].text
    turn(core, "What's my name?", "other")
    assert "Sam" not in independent.events[-1].text
    turn(core, "Call me Jules.", "new")
    turn(core, "What's my name?", "new")
    assert "Jules" in other_session.events[-1].text


@pytest.mark.parametrize(
    "text",
    [
        "She said you can call me Sam.",
        "Call me later.",
        "My name is not Sam.",
        "My name is Sam?",
        "You can call me Sam, but don't save it.",
        "Don't call me Sam.",
    ],
)
def test_name_requires_first_person_assertion(text):
    assert names.introduction(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "If I have an exam tomorrow at 9am",
        "My brother has an exam tomorrow at 9am",
        "I have an exam tomorrow at 19 PM",
        "I have an exam tomorrow at 9:99 AM",
        "I might have an exam tomorrow at 9am",
        "I have an exam tomorrow at 9am?",
    ],
)
def test_English_plan_requires_assertion_and_valid_time(text):
    assert english_dates.event(text) is None


def test_adding_time_does_not_originate_unrequested_plan(core):
    bind(core)
    turn(core, "You can call me Ari, and I have an exam tomorrow at 9am.")
    assert [m.value for m in core.store.memory_items("u")] == ["Ari"]


@pytest.mark.parametrize(("failures", "status"), [(1, "done"), (2, "failed")])
def test_one_durable_retry_of_end_timeout(core, monkeypatch, failures, status):
    real_call = core.cognition.agents.call
    attempts = []

    def transient(job, role, schema, *args, **kwargs):
        if job.kind == "end_consolidation" and schema is Consolidation:
            attempts.append(job.job_id)
            if len(attempts) <= failures:
                raise TimeoutError("simulated extraction timeout")
        return real_call(job, role, schema, *args, **kwargs)

    monkeypatch.setattr(core.cognition.agents, "call", transient)
    bind(core)
    turn(core, "My name is Robin.")
    core.on_session_end("s", "disconnect")
    assert core.wait_idle(12)
    assert len(set(attempts)) == 2
    assert core.store.query("SELECT status,attempt_count FROM end_tasks") == [
        {"status": status, "attempt_count": 2}
    ]
    assert any(m.key == "nickname" and m.value == "Robin" for m in core.store.memory_items("u"))


def test_no_unverified_remember_promise(core):
    assert core.talker.rail.check("I’ll keep that in mind.", Stage.explore)


def test_asr_pause_between_subject_and_day(core):
    port = bind(core)
    turn(core, "请记住我，后天要排练。")
    assert "记住了" in port.events[-1].text
    direct = bind(core, "fresh", "u")
    turn(core, "我后天要做什么？", "fresh")
    assert "排练" in direct.events[-1].text
