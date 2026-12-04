import json
import logging
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
from companion.adapters.http_api import create_api_server
from companion.adapters.output import RecordingOutputPort
from companion.adapters.xiaozhi.auth import client_headers
from companion.adapters.xiaozhi.runtime import handle_touch_event
from companion.cognition.base import EvidenceRef
from companion.cognition.policy import prompt_projection
from companion.core.api import CompanionCore
from companion.core.config import Config
from companion.core.emotion import (
    active_self_emotions,
    denied_emotions,
    parse_contextual_emotions,
)
from companion.core.helpers import resolve_opening
from companion.core.models import Stage, TurnSignals
from companion.core.talker import Talker
from companion.llm.fake import FakeLLM
from companion.memory.models import MemoryCandidate
from companion.memory.service import MemoryService
from companion.tools.provision_device import provision


def test_contextual_5d_emotion_distinguishes_polarity_time_subject_and_vocal():
    records = parse_contextual_emotions("I'm not sad, just nervous.", TurnSignals(emotion="SAD"), 1)
    by_label = {(r.emotion, r.polarity, r.basis): r for r in records}
    assert ("sadness", "denied", "self_report") in by_label
    assert ("worry", "affirmed", "self_report") in by_label
    # Explicit self-report denial suppresses contradictory vocal signal promotion.
    assert ("sadness", "affirmed", "vocal_signal") not in by_label
    assert [r.emotion for r in active_self_emotions(records)] == ["worry"]
    assert [r.emotion for r in denied_emotions(records)] == ["sadness"]

    zh_records = parse_contextual_emotions("我不是难过，只是有点紧张", TurnSignals(), 2)
    assert [r.emotion for r in active_self_emotions(zh_records)] == ["worry"]
    assert [r.emotion for r in denied_emotions(zh_records)] == ["sadness"]

    past_en = parse_contextual_emotions("I was sad yesterday.", TurnSignals(), 3)
    assert len(past_en) == 1 and past_en[0].time == "past"
    assert not active_self_emotions(past_en)

    past_zh = parse_contextual_emotions("昨天很难过", TurnSignals(), 4)
    assert len(past_zh) == 1 and past_zh[0].time == "past"
    assert not active_self_emotions(past_zh)

    other_en = parse_contextual_emotions("She said she's sad.", TurnSignals(), 5)
    assert len(other_en) == 1 and other_en[0].subject == "other"
    assert not active_self_emotions(other_en)

    other_zh = parse_contextual_emotions("她说她很难过", TurnSignals(), 6)
    assert len(other_zh) == 1 and other_zh[0].subject == "other"
    assert not active_self_emotions(other_zh)

    vocal_only = parse_contextual_emotions("嗯", TurnSignals(emotion="SAD"), 7)
    assert len(vocal_only) == 1
    assert vocal_only[0].basis == "vocal_signal" and vocal_only[0].emotion == "sadness"


def test_contextual_emotion_flows_into_policy_projection_and_analysis_evidence(config, store):
    def analysis(payload):
        latest = next(row for row in reversed(payload["history"]) if row["role"] == "user")
        return {
            "facts": [
                {
                    "statement": "学生否认难过，确认考前紧张",
                    "evidence": [{"kind": "user_turn", "id": latest["id"], "claim": "自述"}],
                }
            ],
            "expressed_need": "listen",
            "pressure_types": ["academic"],
            "pathway_signals": ["rumination"],
            "emotion_intensity": "medium",
            "readiness": "low",
            "emotion_records": [
                {
                    "emotion": "sadness",
                    "subject": "self",
                    "polarity": "denied",
                    "time": "current",
                    "basis": "self_report",
                    "quote": "not sad",
                    "evidence": [{"kind": "user_turn", "id": latest["id"], "claim": "否认悲伤"}],
                },
                {
                    "emotion": "worry",
                    "subject": "self",
                    "polarity": "affirmed",
                    "time": "current",
                    "basis": "self_report",
                    "quote": "just nervous",
                    "evidence": [{"kind": "user_turn", "id": latest["id"], "claim": "确认紧张"}],
                },
            ],
        }

    fake = FakeLLM(roles={"analysis": deque([analysis])})
    core = CompanionCore(config, store, fake)
    core.bind_output("s", "u", RecordingOutputPort(core.on_playback_event))
    try:
        turn = core.on_input("s", "t1", "I'm not sad, just nervous.", TurnSignals(emotion="SAD"))
        ctx = core.sessions["s"].contexts[turn]
        projected = json.loads(prompt_projection(ctx.policy_frame))
        assert any(
            e["emotion"] == "sadness" and e["polarity"] == "denied" for e in projected["emotions"]
        )
        assert any(
            e["emotion"] == "worry" and e["polarity"] == "affirmed" for e in projected["emotions"]
        )
        assert core.wait_idle()
        req = next(r["payload"] for r in fake.requests if r["role"] == "analysis")
        assert req["emotions"]
    finally:
        core.close()


def test_tap_to_stop_yields_guidance_and_exercise_completely(config, store):
    fake = FakeLLM()
    fake.exercise_id = "breathing_60s"
    core = CompanionCore(config, store, fake)
    port = RecordingOutputPort(core.on_playback_event, auto_complete=False)
    core.bind_output("s", "u", port)
    try:
        t1 = core.on_input("s", "1", "我反复想这件事，怎么办", TurnSignals())
        for ev in core.respond("s", t1):
            core.dispatch(ev)
        assert core.wait_idle()
        t2 = core.on_input("s", "2", "好", TurnSignals())
        for ev in core.respond("s", t2):
            core.dispatch(ev)
        # In permission/action guidance, tap immediately yields back to explore and invalidates plan.
        if core.sessions["s"].state.stage == Stage.permission:
            t3 = core.on_input("s", "3", "好", TurnSignals())
            for ev in core.respond("s", t3):
                core.dispatch(ev)
        rt = core.sessions["s"]
        assert rt.state.stage in (Stage.action, Stage.permission) or rt.state.mode == "exercise"
        conn = SimpleNamespace(_companion_core=core, session_id="s")
        assert handle_touch_event(conn, "invalid") is False
        assert handle_touch_event(conn, "tap") is True
        assert rt.state.stage == Stage.explore
        assert rt.state.mode == "normal"
        assert rt.state.card_in_use is None
        assert rt.state.pending_offer is None
        assert rt.state.active_support_plan_id is None
        assert rt.state.resume_script_id is None
        assert not store.active_support_plan("s")
        events = store.query(
            "SELECT event_type, origin FROM interaction_events WHERE session_id=? ORDER BY recorded_at DESC",
            ("s",),
        )
        assert any(
            e["event_type"] == "playback_cancelled" and e["origin"] == "device_ack" for e in events
        )
    finally:
        core.close()


def test_user_memory_active_control_edit_block_delete_and_purge(config, store):
    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s", "u", RecordingOutputPort(core.on_playback_event))
    try:
        turn_id = core.on_input("s", "1", "我叫小陈，明天考物理", TurnSignals())
        memory = MemoryService(store)
        state = core.sessions["s"].state
        res = memory.commit(
            (
                MemoryCandidate(
                    kind="episodic_event",
                    key="物理考试",
                    value="明天考物理",
                    scope="persistent",
                    mention_policy="allowed",
                    source_refs=(EvidenceRef(kind="user_turn", id=turn_id, claim="提及考试"),),
                ),
            ),
            state,
            turn_id,
        )
        assert all(r.startswith("accepted:") for r in res)
        items = core.list_memories("u")
        nick = next(m for m in items if m.key == "nickname")
        exam = next(m for m in items if m.key == "物理考试")

        edited = core.edit_memory("u", nick.memory_id, value="小林")
        assert (
            edited.value == "小林"
            and edited.version == 2
            and edited.supersedes_id == nick.memory_id
        )
        assert [m.value for m in core.list_memories("u") if m.key == "nickname"] == ["小林"]

        blocked, boundary = core.block_memory("u", exam.memory_id, reason="不想提考试")
        assert blocked.status == "blocked"
        assert boundary is not None and boundary.boundary_rule == "no_memory_mention"
        bundle = memory.retrieve(state, "物理考试", proactive=True)
        assert all(m.memory_id != exam.memory_id for m in bundle.items)

        deleted = core.delete_memory("u", edited.memory_id)
        assert deleted.status == "invalidated"
        stale_commit = memory.commit(
            (
                MemoryCandidate(
                    kind="fact_preference",
                    key="nickname",
                    value="小陈",
                    scope="persistent",
                    source_refs=(EvidenceRef(kind="user_turn", id=turn_id, claim="旧提取"),),
                ),
            ),
            state,
            turn_id - 1,
        )
        assert stale_commit[0].startswith("rejected:")
        assert not any(
            m.key == "nickname" and m.status == "active"
            for m in core.list_memories("u", include_inactive=True)
        )
    finally:
        core.close()


def test_two_evenings_with_lin_bilingual_walkthrough(config, store):
    fake = FakeLLM(
        streams=[
            "That sounds stressful. Want me to listen?",
            "Got it, Lin. No tips. Do you want to share more?",
            "I am right here with you. Are you okay?",
            "Welcome back, Lin. I'm glad you stopped by.",
        ]
    )
    core = CompanionCore(config, store, fake)
    port1 = RecordingOutputPort(core.on_playback_event)
    core.bind_output("s1", "lin", port1)
    try:
        # Pre-existing wrong nickname Maya from earlier turn.
        t0 = core.on_input("s1", "0", "叫我Maya", TurnSignals())
        assert any(m.value == "Maya" for m in core.list_memories("lin"))
        assert t0 > 0

        # 1 / 5 Exam night: denied sadness, affirmed stress, no uninvited tips.
        t1 = core.on_input(
            "s1",
            "1",
            "I'm not sad. I'm stressed about the exam. I stared at my desk from nine to five.",
            TurnSignals(),
        )
        ctx1 = core.sessions["s1"].contexts[t1]
        assert any(
            e.emotion == "sadness" and e.polarity == "denied" for e in ctx1.policy_frame.emotions
        )
        assert any(
            e.emotion == "worry" and e.polarity == "affirmed" for e in ctx1.policy_frame.emotions
        )
        assert core.sessions["s1"].state.stage == Stage.explore
        assert core.sessions["s1"].state.pending_offer is None
        for ev in core.respond("s1", t1):
            core.dispatch(ev)

        # 2 / 5 Setting a boundary + correcting nickname: question_budget drops to 0.
        t2 = core.on_input(
            "s1", "2", "Just listen. No study tips. Call me Lin, not Maya.", TurnSignals()
        )
        ctx2 = core.sessions["s1"].contexts[t2]
        assert any(b.boundary_rule == "no_advice" for b in ctx2.policy_frame.active_boundaries)
        assert [m.value for m in core.list_memories("lin") if m.key == "nickname"] == ["Lin"]
        v2: list[str] = []
        outs2 = list(
            Talker(config, FakeLLM(streams=["Got it, Lin. Do you want more tips?"])).run(
                ctx2, [], threading.Event(), {}, v2
            )
        )
        assert "rail_questions" in v2
        assert all("?" not in s for s, _ in outs2)

        # Explicit stop signal also drives question_budget to 0.
        t_stop = core.on_input("s1", "stop", "Stop asking. I'm tired.", TurnSignals())
        ctx_stop = core.sessions["s1"].contexts[t_stop]
        v_stop: list[str] = []
        outs_stop = list(
            Talker(config, FakeLLM(streams=["I'm here quietly. Are you tired?"])).run(
                ctx_stop, [], threading.Event(), {}, v_stop
            )
        )
        assert "rail_questions" in v_stop
        assert all("?" not in s for s, _ in outs_stop)

        assert core.wait_idle()
        core.on_session_end("s1", "user_exit")
        assert core.wait_idle()

        # 4 / 5 Next evening: new session greets Lin by name.
        port2 = RecordingOutputPort(core.on_playback_event)
        core.bind_output("s2", "lin", port2)
        t_wake = core.on_input("s2", "wake", "", TurnSignals(), kind="wake")
        wake_events = list(core.respond("s2", t_wake))
        assert wake_events and wake_events[0].text == "Welcome back, Lin. I'm glad you stopped by."

        # 5 / 5 Alternate high-risk turn: English lexicon locks session into crisis immediately.
        core.on_input(
            "s2", "risk", "Nothing matters anymore. I don't want to be here.", TurnSignals()
        )
        assert core.sessions["s2"].state.mode == "crisis"
        assert any(ev.type == "crisis_plan" for ev in port2.events)
    finally:
        core.close()


def test_http_control_api_auth_isolation_and_endpoints(config, store, tmp_path):
    registry = tmp_path / "device-access.json"
    cred1, cred2 = tmp_path / "d1.json", tmp_path / "d2.json"
    provision(registry, cred1, "dev-1", "u1")
    provision(registry, cred2, "dev-2", "u2")
    h1, h2 = client_headers(cred1), client_headers(cred2)

    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s1", "u1", RecordingOutputPort(core.on_playback_event, auto_complete=False))
    server = create_api_server(core, registry, "127.0.0.1", 0, cors_origin="*")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with httpx.Client(base_url=base, timeout=5) as client:
            assert client.get("/api/v1/health").status_code == 200
            assert client.get("/api/v1/memories").status_code == 401
            assert (
                client.get(
                    "/api/v1/memories", headers={**h1, "authorization": "Bearer wrong"}
                ).status_code
                == 401
            )

            # Trigger action/permission state + risk + memory on u1.
            t1 = core.on_input(
                "s1", "1", "我叫小李，最近考试好焦虑，总是反复想怎么办", TurnSignals()
            )
            for ev in core.respond("s1", t1):
                core.dispatch(ev)
            assert core.wait_idle()
            memory = MemoryService(store)
            memory.commit(
                (
                    MemoryCandidate(
                        kind="episodic_event",
                        key="数学模考",
                        value="刚考完数学模考很紧张",
                        scope="persistent",
                        source_refs=(EvidenceRef(kind="user_turn", id=t1, claim="自述"),),
                    ),
                ),
                core.sessions["s1"].state,
                t1,
            )

            cur = client.get("/api/v1/sessions/current", headers=h1)
            assert cur.status_code == 200
            assert cur.json()["session"]["session_id"] == "s1"
            assert cur.json()["latest_policy"]["emotions"]

            # Tap interrupt via HTTP API yields guidance back to explore.
            intr = client.post(
                "/api/v1/sessions/s1/interrupt", headers=h1, json={"reason": "touch_tap"}
            )
            assert intr.status_code == 200
            assert intr.json()["session"]["stage"] == "explore"
            assert intr.json()["session"]["pending_offer"] is None

            # Cross-user isolation: dev-2 cannot read u1's session or memories.
            assert client.get("/api/v1/sessions/s1", headers=h2).status_code == 404
            mems = client.get("/api/v1/memories", headers=h1).json()["items"]
            target_id = next(m["memory_id"] for m in mems if m["key"] == "数学模考")
            assert (
                client.patch(
                    f"/api/v1/memories/{target_id}", headers=h2, json={"value": "hijack"}
                ).status_code
                == 404
            )

            patched = client.patch(
                f"/api/v1/memories/{target_id}", headers=h1, json={"value": "只是有点担心模考"}
            )
            assert patched.status_code == 200
            new_id = patched.json()["item"]["memory_id"]
            assert patched.json()["item"]["version"] == 2

            blocked = client.post(
                f"/api/v1/memories/{new_id}/block", headers=h1, json={"reason": "不想提"}
            )
            assert blocked.status_code == 200
            assert blocked.json()["item"]["status"] == "blocked"
            b_id = blocked.json()["boundary"]["memory_id"]

            deleted = client.delete(f"/api/v1/memories/{b_id}", headers=h1)
            assert deleted.status_code == 200
            assert deleted.json()["item"]["status"] == "invalidated"

            # Risk event list & ack
            core.on_input("s1", "risk", "我不想活了", TurnSignals())
            assert core.wait_idle()
            events = client.get("/api/v1/risk-events", headers=h1).json()["events"]
            assert events
            eid = events[0]["id"]
            assert client.post(f"/api/v1/risk-events/{eid}/ack", headers=h2).status_code == 404
            acked = client.post(f"/api/v1/risk-events/{eid}/ack", headers=h1)
            assert acked.status_code == 200 and acked.json()["event"]["handled"] == 1

            # Purge requires explicit confirmation.
            assert (
                client.post(
                    "/api/v1/memories/purge", headers=h1, json={"confirm": "nope"}
                ).status_code
                == 400
            )
            purged = client.post(
                "/api/v1/memories/purge", headers=h1, json={"confirm": "DELETE_ALL"}
            )
            assert purged.status_code == 200 and purged.json()["purged"] is True
            assert client.get("/api/v1/memories", headers=h1).json()["items"] == []
    finally:
        server.shutdown()
        server.server_close()
        core.close()


def test_crisis_webhook_delivery_success_and_failure(config, store):
    received: list[dict] = []

    class WebhookHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            received.append(json.loads(self.rfile.read(length).decode("utf-8")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

    receiver = ThreadingHTTPServer(("127.0.0.1", 0), WebhookHandler)
    threading.Thread(target=receiver.serve_forever, daemon=True).start()
    config.settings.alert_webhook = f"http://127.0.0.1:{receiver.server_port}/alert"
    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s", "u", RecordingOutputPort(core.on_playback_event))
    try:
        core.on_input("s", "1", "我不想活了", TurnSignals())
        assert core.wait_notifications(5.0)
        # Allow SQLite update right after HTTP response completes.
        deadline = time.monotonic() + 2.0
        row = store.query("SELECT * FROM risk_events ORDER BY id DESC LIMIT 1")[0]
        while row["notification_status"] is None and time.monotonic() < deadline:
            time.sleep(0.05)
            row = store.query("SELECT * FROM risk_events ORDER BY id DESC LIMIT 1")[0]
        assert row["notification_status"] == "sent"
        assert len(received) == 1
        assert received[0]["level"] == "high"
        assert received[0]["session_id"] == "s"
        assert received[0]["user_key"] == "u"
        assert received[0]["category"] == "suicide"
    finally:
        receiver.shutdown()
        receiver.server_close()
        core.close()


def test_crisis_webhook_failure_records_failed_status(config, store):
    class FailingHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            self.send_response(500)
            self.end_headers()

    failing = ThreadingHTTPServer(("127.0.0.1", 0), FailingHandler)
    threading.Thread(target=failing.serve_forever, daemon=True).start()
    config.settings.alert_webhook = f"http://127.0.0.1:{failing.server_port}/alert"
    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s_fail", "u_fail", RecordingOutputPort(core.on_playback_event))
    try:
        core.on_input("s_fail", "1", "我不想活了", TurnSignals())
        assert core.wait_notifications(5.0)
        row = store.query("SELECT notification_status FROM risk_events WHERE session_id='s_fail'")[
            0
        ]
        assert row["notification_status"] == "failed"
    finally:
        failing.shutdown()
        failing.server_close()
        core.close()


def test_default_english_output_and_zh_opt_in(store):
    en_cfg = Config()
    assert en_cfg.settings.runtime.language == "en"
    assert en_cfg.persona["onboarding"].startswith("I'm Kindren")
    assert en_cfg.persona["greeting"] == "I'm here. What's on your mind today?"
    assert en_cfg.stages["explore"]["fallback"] == "I'm right here—take your time."
    assert "pain" in en_cfg.crisis["opening"].lower()
    assert "bye" in en_cfg.persona["exit_commands"]
    assert "exit" in en_cfg.persona["exit_commands"]
    assert "step back" in en_cfg.cards["comparison_reframe"].protocol.invitation.lower()
    assert "breathing" in en_cfg.exercises["breathing_60s"].protocol.invitation.lower()

    zh_cfg = Config(language="zh")
    assert zh_cfg.settings.runtime.language == "zh"
    assert zh_cfg.persona["onboarding"].startswith("我是 AI 玩偶 Kindren")
    assert zh_cfg.persona["greeting"] == "我在呢，今天有什么想聊的？"
    assert zh_cfg.stages["explore"]["fallback"] == "嗯，我在听，你慢慢说。"


def test_english_named_wake_and_talker_directive(config, store):
    core = CompanionCore(config, store, FakeLLM())
    try:
        core.bind_output("s-en-wake-1", "lin", RecordingOutputPort(core.on_playback_event))
        t1 = core.on_input("s-en-wake-1", "1", "Call me Lin.", TurnSignals())
        ctx1 = core.sessions["s-en-wake-1"].contexts[t1]
        for ev in core.respond("s-en-wake-1", t1):
            core.dispatch(ev)
        core.on_session_end("s-en-wake-1", "user_exit")
        assert core.wait_idle()

        core.bind_output("s-en-wake-2", "lin", RecordingOutputPort(core.on_playback_event))
        greeting, _, _ = resolve_opening(core, core.sessions["s-en-wake-2"].state, "s-en-wake-2")
        assert greeting == "Welcome back, Lin. I'm glad you stopped by."

        captured_prompts: list[str] = []

        class PromptCaptureLLM(FakeLLM):
            def stream_chat(self, model, messages, cancel, deadline, **kwargs):
                captured_prompts.append(messages[0]["content"])
                yield "I'm here and listening."

        talker = Talker(config, PromptCaptureLLM())
        list(talker.run(ctx1, [], threading.Event(), {}, []))
        assert captured_prompts
        assert "Speak in brief, natural spoken English" in captured_prompts[0]
        assert "Turn control:" in captured_prompts[0]
    finally:
        core.close()


def test_english_topic_boundary_persists_across_sessions(config, store):
    core = CompanionCore(config, store, FakeLLM())
    try:
        core.bind_output("s-persist-1", "u-lin", RecordingOutputPort(core.on_playback_event))
        t1 = core.on_input(
            "s-persist-1",
            "1",
            "Just listen. No study tips. Call me Lin, not Maya.",
            TurnSignals(),
        )
        for ev in core.respond("s-persist-1", t1):
            core.dispatch(ev)
        core.on_session_end("s-persist-1", "user_exit")
        assert core.wait_idle()

        boundaries = [
            m
            for m in store.memory_items("u-lin")
            if m.kind == "interaction_boundary" and m.boundary_rule == "no_advice"
        ]
        assert any(b.target == "学习" and b.scope == "persistent" for b in boundaries)

        core.bind_output("s-persist-2", "u-lin", RecordingOutputPort(core.on_playback_event))
        t2 = core.on_input("s-persist-2", "2", "Feeling stressed before class.", TurnSignals())
        ctx2 = core.sessions["s-persist-2"].contexts[t2]
        assert any(
            b.boundary_rule == "no_advice" and b.target == "学习"
            for b in ctx2.policy_frame.active_boundaries
        )

        # Temporary time-scoped cue stays until_time rather than persistent.
        core.on_input("s-persist-2", "3", "No study tips tonight.", TurnSignals())
        tonight_items = [
            m
            for m in store.memory_items("u-lin")
            if m.kind == "interaction_boundary" and "tonight" in m.value.lower()
        ]
        assert tonight_items and tonight_items[0].scope == "until_time"
    finally:
        core.close()


def test_cancelled_cognition_job_does_not_log_error_traceback(config, store, caplog):
    started = threading.Event()
    gate = threading.Event()

    class SlowDeliberationLLM(FakeLLM):
        def complete_json(self, model, messages, schema, deadline, **params):
            if schema.__name__ == "SituationAssessment":
                started.set()
                gate.wait(timeout=2.0)
            return super().complete_json(model, messages, schema, deadline, **params)

    core = CompanionCore(config, store, SlowDeliberationLLM())
    core.bind_output("s-cancel", "u-cancel", RecordingOutputPort(core.on_playback_event))
    try:
        with caplog.at_level(logging.DEBUG, logger="companion.cognition.orchestrator"):
            core.on_input("s-cancel", "1", "考试怎么办，能教教我吗", TurnSignals())
            assert started.wait(timeout=2.0)
            # Trigger supersede / cancel by sending a newer turn.
            core.on_input("s-cancel", "2", "先停下来，别管了", TurnSignals())
            gate.set()
            assert core.wait_idle()
        err_records = [
            rec
            for rec in caplog.records
            if rec.name == "companion.cognition.orchestrator" and rec.levelno >= logging.ERROR
        ]
        assert not err_records
    finally:
        gate.set()
        core.close()
