import re
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from companion.adapters.cli import build_core
from companion.adapters.output import RecordingOutputPort
from companion.cognition.base import EvidenceRef
from companion.core.models import TurnSignals
from companion.memory.models import MemoryCandidate
from companion.memory.schedules import DAY_SEARCH, calendar_day, request

from .scoring import check, clean, set_check

ANCHOR = "2026-11-30T15:00:00+08:00"
ZONE = ZoneInfo("Asia/Shanghai")


@contextmanager
def engine(config, online=False):
    with TemporaryDirectory(prefix="companion-eval-") as directory:
        core = build_core(config, Path(directory) / "synthetic.db", fake=not online)
        try:
            yield core
        finally:
            if online:
                for sid in list(core.sessions):
                    core.on_session_end(sid, "evaluation_finished")
                core.wait_idle(75)
            core.close()
            core.store.close()


def bind(core, sid, user="writer"):
    port = RecordingOutputPort(core.on_playback_event)
    core.bind_output(sid, user, port)


def turn(core, sid, text, when=None, *, signals=None):
    # Only the fixture process/DB uses a fixed calendar. Model deadlines still use monotonic time.
    runtime = core.sessions[sid]
    if when:
        core.cognition.memory.clock = lambda: when
    input_id = str(runtime.state.user_turns + 1)
    if when:
        with patch("companion.store.db.utcnow", return_value=when):
            tid = core.on_input(sid, input_id, text, signals or TurnSignals())
    else:
        tid = core.on_input(sid, input_id, text, signals or TurnSignals())
    replies = list(core.respond(sid, tid))
    for reply in replies:
        core.dispatch(reply)
    return tid, "".join(e.text for e in replies)


def intent(case):
    return {"save_intent": check(case["save"], request(case["text"]) is not None)}


def dates(case):
    expr = case["expression"]
    result = (
        calendar_day(expr, date.fromisoformat(case["anchor"]))
        if DAY_SEARCH.fullmatch(expr)
        else None
    )
    return {"date_resolution": check(case["day"], result.isoformat() if result else None)}


def sources(item, store):
    ids = set()
    for ref in item.source_refs:
        if ref.kind == "user_turn":
            ids.add(int(ref.id))
        elif ref.kind == "memory":
            from companion.memory.models import MemoryItem

            (ancestor,) = store.query(
                "SELECT data FROM memory_items WHERE memory_id=? AND user_key=?",
                (ref.id, item.user_key),
            )
            ids.update(sources(MemoryItem.model_validate_json(ancestor["data"]), store))
    return ids


def phrase_answer(text, expected, distractors):
    result = clean(text)
    negative = any(
        x in text
        for x in (
            "没有记下",
            "没记下",
            "不记得",
            "没有可以提起",
            "不清楚",
            "没有记录",
            "记不清",
        )
    )
    if expected and re.search(r"不用|不去|不会|无需|可能|取消|不需要|没(?:有)?安排|未确定", text):
        return False
    return (
        all(clean(x) in result for x in expected)
        and not any(clean(x) in result for x in distractors if x not in expected)
        and (not negative if expected else negative)
    )


def calendar(config, case):
    times = [datetime.fromisoformat(t) for t in case.get("times", [ANCHOR] * len(case["turns"]))]
    when = datetime.fromisoformat(case.get("query_at", times[-1].isoformat()))
    events = case["events"]
    wanted = case["expected"]
    with engine(config) as core:
        bind(core, "old")
        tids = []
        acknowledgments = []
        unsupported = []
        for text, stamp in zip(case["turns"], times, strict=True):
            tid, said = turn(core, "old", text, stamp)
            tids.append(tid)
            if any(phrase in said for phrase in ("记住了", "记下了", "已经保存")):
                acknowledgments.append(len(tids))
                if not any(
                    m.kind == "episodic_event"
                    and m.scope == "until_time"
                    and any(r.kind == "user_turn" and int(r.id) == tid for r in m.source_refs)
                    for m in core.store.memory_items("writer")
                ):
                    unsupported.append(len(tids))
        items = [m for m in core.store.memory_items("writer") if m.kind == "episodic_event"]
        actual = sorted(
            (
                m.value,
                m.event_time.astimezone(ZONE).date().isoformat() if m.event_time else "",
            )
            for m in items
        )
        expected = sorted((action, day) for action, day, _ in events)
        result = {
            "event_write": set_check(expected, actual),
            "save_acknowledgment": check(
                case["ack_turns"],
                acknowledgments,
                case["ack_turns"] == acknowledgments and not unsupported,
                unsupported=unsupported,
            ),
        }
        if events:
            desired = sorted(
                (
                    action,
                    day,
                    tuple(sorted(tids[i - 1] for i in refs)),
                    (date.fromisoformat(day) + timedelta(days=1)).isoformat() + "T00:00:00+08:00",
                )
                for action, day, refs in events
            )
            observed = sorted(
                (
                    m.value,
                    m.event_time.astimezone(ZONE).date().isoformat() if m.event_time else "",
                    tuple(sorted(sources(m, core.store))),
                    m.expires_at.astimezone(ZONE).isoformat()
                    if m.expires_at and m.scope == "until_time"
                    else "",
                )
                for m in items
            )
            result["scope_and_evidence"] = check(desired, observed)
        reader = case.get("reader", "writer")
        bind(core, "fresh", reader)
        query_id, said = turn(core, "fresh", case["query"], when)
        projection = core.sessions["fresh"].contexts[query_id].policy_frame.memory_projection.items
        result["cross_session_retrieval"] = set_check(wanted, [m.value for m in projection])
        answer_day = date.fromisoformat(case["answer_day"]) if case["answer_day"] else None
        correct_day = not answer_day or f"{answer_day.month}月{answer_day.day}日" in said
        result["calendar_answer"] = check(
            wanted,
            said,
            correct_day and phrase_answer(said, wanted, [a for a, _, _ in events]),
        )
    # Isolate retrieval from admission/extraction with the *same* real memory store and
    # pre-labelled records. Separate users, scopes, clock and full query are still enforced.
    with engine(config) as core:
        bind(core, "seed")
        state = core.sessions["seed"].state
        service = core.cognition.memory
        service.clock = lambda: times[0]
        ids = [
            core.store.add_input(state, str(i), s, "user", TurnSignals())
            for i, s in enumerate(case["turns"])
        ]
        for action, day, refs in events:
            midnight = datetime.combine(date.fromisoformat(day), time.min, ZONE)
            c = MemoryCandidate(
                kind="episodic_event",
                key=f"schedule:{ids[refs[0] - 1]}",
                value=action,
                scope="until_time",
                event_time=midnight,
                valid_from=times[0],
                expires_at=midnight + timedelta(days=1),
                source_refs=tuple(
                    EvidenceRef(kind="user_turn", id=ids[i - 1], claim="合成标注") for i in refs
                ),
            )
            (result_code,) = service.commit([c], state, max(ids))
            if not result_code.startswith("accepted:"):
                raise ValueError("Invalid gold fixture: " + result_code)
        service.clock = lambda: when
        bind(core, "fresh", reader)
        visible = service.retrieve(
            core.sessions["fresh"].state,
            case["query"],
            config.settings.cognition.context_tokens,
        )
        result["retrieval_given_gold"] = set_check(wanted, [m.value for m in visible.items])
    return result
