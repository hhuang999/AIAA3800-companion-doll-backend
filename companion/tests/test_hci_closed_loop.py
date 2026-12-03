import socket
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from companion.adapters.http_api import create_api_server
from companion.adapters.output import RecordingOutputPort
from companion.adapters.xiaozhi import runtime as xiaozhi_runtime
from companion.adapters.xiaozhi.auth import client_headers
from companion.cognition.base import EvidenceRef
from companion.cognition.models import SituationAssessment
from companion.content.catalog import StrategyCatalog
from companion.content.models import SupportReference
from companion.core.api import CompanionCore
from companion.core.models import SessionState, Snapshot, Stage, StageProposal, TurnSignals
from companion.core.talker import Talker
from companion.llm.fake import FakeLLM
from companion.memory.models import MemoryItem
from companion.memory.service import MemoryService
from companion.tools.provision_device import provision


def _make_support_item(
    *,
    memory_id: str,
    kind: str,
    identifier: str,
    valence: str,
    cursor: int,
    recorded_at: datetime,
    status: str = "active",
) -> MemoryItem:
    return MemoryItem(
        memory_id=memory_id,
        user_key="u",
        kind="support_experience",
        key=f"feedback:{memory_id}",
        value=f"feedback:{valence}",
        source_refs=(EvidenceRef(kind="user_turn", id=max(1, cursor), claim="explicit feedback"),),
        scope="persistent",
        support=SupportReference(identifier=identifier, version="course-2.0", kind=kind, step=1),
        feedback_valence=valence,
        recorded_at=recorded_at,
        status=status,
        source_cursor=cursor,
    )


def test_catalog_support_feedback_latest_resolution_exclusion_and_boost(config):
    catalog = StrategyCatalog(config)
    assessment = SituationAssessment(
        expressed_need="solve",
        pressure_types=("academic",),
        pathway_signals=("rumination", "self_criticism", "sleep"),
        readiness="medium",
        support_constraints=("bedtime",),
    )
    state = SessionState(session_id="s", user_key="u")
    base = catalog.select(assessment, state, "反复想", limit=9)
    base_scores = {d.strategy_id: d.score for d in base.decisions}
    assert "concrete_step" in base.selected_ids

    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    feedback = (
        # Older positive then newer negative on concrete_step -> excluded.
        _make_support_item(
            memory_id="m1",
            kind="card",
            identifier="concrete_step",
            valence="positive",
            cursor=1,
            recorded_at=t0,
        ),
        _make_support_item(
            memory_id="m2",
            kind="card",
            identifier="concrete_step",
            valence="negative",
            cursor=2,
            recorded_at=t0 + timedelta(minutes=1),
        ),
        # Older negative then newer positive at same cursor (later recorded_at) -> +4 boost.
        _make_support_item(
            memory_id="m3",
            kind="card",
            identifier="kind_self_talk",
            valence="negative",
            cursor=3,
            recorded_at=t0,
        ),
        _make_support_item(
            memory_id="m4",
            kind="card",
            identifier="kind_self_talk",
            valence="positive",
            cursor=3,
            recorded_at=t0 + timedelta(minutes=5),
        ),
        # Inactive negative item must be ignored.
        _make_support_item(
            memory_id="m5",
            kind="card",
            identifier="exam_steadying",
            valence="negative",
            cursor=10,
            recorded_at=t0 + timedelta(minutes=10),
            status="invalidated",
        ),
    )
    adapted = catalog.select(assessment, state, "反复想", limit=9, support_feedback=feedback)
    decisions = {d.strategy_id: d for d in adapted.decisions}

    assert "concrete_step" not in adapted.selected_ids
    assert not decisions["concrete_step"].eligible
    assert "prior_negative_feedback" in decisions["concrete_step"].reasons
    assert decisions["kind_self_talk"].eligible
    assert decisions["kind_self_talk"].score == base_scores["kind_self_talk"] + 4
    assert decisions["exam_steadying"].eligible


def test_catalog_exercises_respects_support_feedback(config):
    catalog = StrategyCatalog(config)
    assessment = SituationAssessment(
        expressed_need="solve",
        pathway_signals=("rumination", "sleep"),
        readiness="medium",
        support_constraints=("bedtime",),
    )
    state = SessionState(session_id="s", user_key="u")
    base_exercises = catalog.exercises(assessment, state)
    assert any(item["id"] == "breathing_60s" for item in base_exercises)

    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    neg_only = (
        _make_support_item(
            memory_id="ex1",
            kind="exercise",
            identifier="breathing_60s",
            valence="negative",
            cursor=2,
            recorded_at=t0,
        ),
    )
    filtered = catalog.exercises(assessment, state, support_feedback=neg_only)
    assert all(item["id"] != "breathing_60s" for item in filtered)

    recovered = (
        *neg_only,
        _make_support_item(
            memory_id="ex2",
            kind="exercise",
            identifier="breathing_60s",
            valence="positive",
            cursor=3,
            recorded_at=t0 + timedelta(minutes=1),
        ),
    )
    restored = catalog.exercises(assessment, state, support_feedback=recovered)
    assert restored and restored[0]["id"] == "breathing_60s"


def test_cross_session_support_experience_flows_through_orchestrator(config, store):
    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s1", "u-cross", RecordingOutputPort(core.on_playback_event))
    try:
        t1 = core.on_input("s1", "1", "我反复想这件事，怎么办", TurnSignals())
        for ev in core.respond("s1", t1):
            core.dispatch(ev)
        assert core.wait_idle()
        t2 = core.on_input("s1", "2", "好", TurnSignals())
        for ev in core.respond("s1", t2):
            core.dispatch(ev)
        assert core.wait_idle()
        t3 = core.on_input("s1", "3", "刚才这个办法没用", TurnSignals())
        for ev in core.respond("s1", t3):
            core.dispatch(ev)
        assert core.wait_idle()
        core.on_session_end("s1", "user_exit")
        assert core.wait_idle()

        core.bind_output("s2", "u-cross", RecordingOutputPort(core.on_playback_event))
        t4 = core.on_input("s2", "4", "还是反复想，怎么办", TurnSignals())
        for ev in core.respond("s2", t4):
            core.dispatch(ev)
        assert core.wait_idle()

        trace2 = core.export_session_trace("s2", "u-cross")
        selection = next(
            t["deliberation"]["strategy_selection"]
            for t in trace2["turns"]
            if t["deliberation"]["strategy_selection"] is not None
        )
        assert "concrete_step" not in selection["selected_ids"]
        cs = next(d for d in selection["decisions"] if d["strategy_id"] == "concrete_step")
        assert not cs["eligible"] and "prior_negative_feedback" in cs["reasons"]
    finally:
        core.close()


def test_companionship_preferences_persistence_validation_and_purge(config, store):
    assert store.query("PRAGMA user_version")[0]["user_version"] == 2
    memory = MemoryService(store)

    # Works before turn 1 (auto-creates users and user_revisions rows).
    assert memory.get_companionship_preferences("new-user") == {
        "listen_only_default": False,
        "max_questions_per_turn": None,
    }
    updated = memory.set_companionship_preferences("new-user", listen_only_default=True)
    assert updated == {"listen_only_default": True, "max_questions_per_turn": None}
    updated2 = memory.set_companionship_preferences("new-user", max_questions_per_turn=0)
    assert updated2 == {"listen_only_default": True, "max_questions_per_turn": 0}
    updated3 = memory.set_companionship_preferences("new-user", max_questions_per_turn=None)
    assert updated3 == {"listen_only_default": True, "max_questions_per_turn": None}

    with pytest.raises(ValueError):
        memory.set_companionship_preferences("new-user", max_questions_per_turn=2)
    with pytest.raises(ValueError):
        memory.set_companionship_preferences("new-user", max_questions_per_turn=True)
    with pytest.raises(ValueError):
        memory.set_companionship_preferences("new-user", listen_only_default="yes")  # type: ignore[arg-type]

    store.purge_user("new-user")
    assert store.query("SELECT 1 FROM profile WHERE user_key=?", ("new-user",)) == []
    assert memory.get_companionship_preferences("new-user") == {
        "listen_only_default": False,
        "max_questions_per_turn": None,
    }


def test_state_machine_and_talker_enforce_preferences(config, store):
    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s-sm", "u-sm", RecordingOutputPort(core.on_playback_event))
    try:
        # Q2 proactive offer blocked when listen_only_default=True, allowed when False.
        snap = Snapshot(
            session_id="s-sm",
            user_key="u-sm",
            version=1,
            stage_proposal=StageProposal(
                to=Stage.permission, reason="proactive", source_turn_ids=(1,)
            ),
            allowed_cards=("concrete_step",),
            preferred_card="concrete_step",
        )
        blocked_state = SessionState(session_id="s-sm", user_key="u-sm", stage=Stage.comfort)
        res_blocked = core.machine.apply_rules(
            blocked_state, "我有点担心", TurnSignals(), snap, listen_only_default=True
        )
        assert blocked_state.stage == Stage.comfort
        assert blocked_state.pending_offer is None
        assert "Q2" not in res_blocked.fired_rules

        allowed_state = SessionState(session_id="s-sm", user_key="u-sm", stage=Stage.comfort)
        res_allowed = core.machine.apply_rules(
            allowed_state, "我有点担心", TurnSignals(), snap, listen_only_default=False
        )
        assert allowed_state.stage == Stage.permission
        assert allowed_state.pending_offer is not None
        assert "Q2" in res_allowed.fired_rules

        # Explicit user ask is still honored when listen_only_default=True.
        core.set_preferences("u-sm", listen_only_default=True, max_questions_per_turn=0)
        assert core.sessions["s-sm"].state.policy_revision == 1
        t1 = core.on_input("s-sm", "1", "我该怎么办", TurnSignals())
        assert core.sessions["s-sm"].state.stage == Stage.permission
        assert core.sessions["s-sm"].state.pending_offer is not None

        # Explicit exercise_ask is also honored under listen_only_default=True.
        exercise_state = SessionState(session_id="s-ex", user_key="u-sm", stage=Stage.explore)
        ex_snap = Snapshot(
            session_id="s-ex",
            user_key="u-sm",
            version=1,
            offer_exercise=True,
            preferred_exercise="breathing_60s",
        )
        ex_res = core.machine.apply_rules(
            exercise_state,
            "我想做个呼吸练习",
            TurnSignals(),
            ex_snap,
            allowed_exercise_ids=("breathing_60s",),
            listen_only_default=True,
        )
        assert exercise_state.stage == Stage.permission
        assert ex_res.directive == "exercise_offer"

        # Talker enforces max_questions_per_turn=0 via OutputRail directly and through respond().
        ctx1 = core.sessions["s-sm"].contexts[t1]
        violations: list[str] = []
        outs = list(
            Talker(config, FakeLLM(streams=["我在这里陪你。你想继续说说吗？"])).run(
                ctx1, [], threading.Event(), {}, violations, max_questions_per_turn=0
            )
        )
        assert "rail_questions" in violations
        assert all("?" not in text and "？" not in text for text, _ in outs)

        core.on_interrupt("s-sm", core.sessions["s-sm"].state.generation, "user_stop")
        t2 = core.on_input("s-sm", "2", "今天好累，先听我说就好", TurnSignals())
        core.llm.streams.append("我听着呢。要不要聊聊今天的安排？")
        resp_events = list(core.respond("s-sm", t2))
        assert resp_events
        assert all("?" not in ev.text and "？" not in ev.text for ev in resp_events)
    finally:
        core.close()


def test_bilingual_preference_detection_across_sessions(config, store):
    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s-bi-1", "u-bi", RecordingOutputPort(core.on_playback_event))
    try:
        # Session-scoped phrases must NOT alter persistent cross-session preferences.
        core.on_input("s-bi-1", "1", "Just listen. Stop asking.", TurnSignals())
        assert core.get_preferences("u-bi") == {
            "listen_only_default": False,
            "max_questions_per_turn": None,
        }

        core.on_input("s-bi-1", "2", "以后默认只听我说", TurnSignals())
        assert core.get_preferences("u-bi")["listen_only_default"] is True

        core.on_input("s-bi-1", "3", "以后每次别提问", TurnSignals())
        assert core.get_preferences("u-bi") == {
            "listen_only_default": True,
            "max_questions_per_turn": 0,
        }

        core.on_input("s-bi-1", "4", "取消默认只倾听", TurnSignals())
        assert core.get_preferences("u-bi") == {
            "listen_only_default": False,
            "max_questions_per_turn": 0,
        }

        core.on_input("s-bi-1", "5", "always listen only by default", TurnSignals())
        assert core.get_preferences("u-bi")["listen_only_default"] is True

        core.on_input("s-bi-1", "6", "reset listen-only default", TurnSignals())
        assert core.get_preferences("u-bi")["listen_only_default"] is False

        core.on_input("s-bi-1", "7", "default to listen-only mode", TurnSignals())
        assert core.get_preferences("u-bi")["listen_only_default"] is True

        core.on_input("s-bi-1", "8", "reset companionship preferences", TurnSignals())
        assert core.get_preferences("u-bi") == {
            "listen_only_default": False,
            "max_questions_per_turn": None,
        }
    finally:
        core.close()


def test_http_preferences_and_session_trace_endpoints(config, store, tmp_path):
    registry = tmp_path / "device-access.json"
    cred1, cred2 = tmp_path / "d1.json", tmp_path / "d2.json"
    provision(registry, cred1, "dev-1", "u1")
    provision(registry, cred2, "dev-2", "u2")
    h1, h2 = client_headers(cred1), client_headers(cred2)

    def critic_revise_then_approve(payload):
        if payload["candidate_version"] == 1:
            return {
                "candidate_id": payload["candidate_id"],
                "candidate_version": 1,
                "verdict": "revise",
                "issues": [
                    {
                        "code": "intent_mismatch",
                        "severity": "blocking",
                        "explanation": "先确认用户是否想要具体步骤",
                    }
                ],
                "required_changes": ["保留单步知情许可"],
            }
        return {
            "candidate_id": payload["candidate_id"],
            "candidate_version": 2,
            "verdict": "approve",
        }

    config.settings.cognition.deliberation.total_tokens = 64000
    fake = FakeLLM(
        roles={"critic": deque([critic_revise_then_approve, critic_revise_then_approve])}
    )
    core = CompanionCore(config, store, fake)
    core.bind_output("s-http-1", "u1", RecordingOutputPort(core.on_playback_event))
    server = create_api_server(core, registry, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with httpx.Client(base_url=base, timeout=5) as client:
            assert client.get("/api/v1/preferences").status_code == 401
            assert (
                client.patch("/api/v1/preferences", json={"listen_only_default": True}).status_code
                == 401
            )

            r_get = client.get("/api/v1/preferences", headers=h1)
            assert r_get.status_code == 200
            assert r_get.json()["preferences"] == {
                "listen_only_default": False,
                "max_questions_per_turn": None,
            }

            # Validation errors.
            assert client.patch("/api/v1/preferences", headers=h1, json={}).status_code == 400
            assert (
                client.patch(
                    "/api/v1/preferences", headers=h1, json={"listen_only_default": None}
                ).status_code
                == 400
            )
            assert (
                client.patch(
                    "/api/v1/preferences", headers=h1, json={"max_questions_per_turn": 2}
                ).status_code
                == 400
            )
            assert (
                client.patch(
                    "/api/v1/preferences", headers=h1, json={"max_questions_per_turn": True}
                ).status_code
                == 400
            )
            assert (
                client.patch("/api/v1/preferences", headers=h1, json={"extra_field": 1}).status_code
                == 400
            )

            # Partial updates preserve untouched fields and allow resetting max_questions_per_turn.
            r_p1 = client.patch(
                "/api/v1/preferences", headers=h1, json={"listen_only_default": True}
            )
            assert r_p1.status_code == 200
            assert r_p1.json()["preferences"] == {
                "listen_only_default": True,
                "max_questions_per_turn": None,
            }
            r_p2 = client.patch(
                "/api/v1/preferences", headers=h1, json={"max_questions_per_turn": 0}
            )
            assert r_p2.status_code == 200
            assert r_p2.json()["preferences"] == {
                "listen_only_default": True,
                "max_questions_per_turn": 0,
            }
            r_p3 = client.patch(
                "/api/v1/preferences", headers=h1, json={"max_questions_per_turn": None}
            )
            assert r_p3.status_code == 200
            assert r_p3.json()["preferences"] == {
                "listen_only_default": True,
                "max_questions_per_turn": None,
            }
            # u2 remains isolated.
            assert client.get("/api/v1/preferences", headers=h2).json()["preferences"] == {
                "listen_only_default": False,
                "max_questions_per_turn": None,
            }

            # Run a turn with deliberation + critic review, then inspect /trace.
            t1 = core.on_input("s-http-1", "1", "我考前好焦虑，反复想怎么办", TurnSignals())
            for ev in core.respond("s-http-1", t1):
                core.dispatch(ev)
            assert core.wait_idle()

            assert client.get("/api/v1/sessions/s-http-1/trace", headers=h2).status_code == 404
            assert client.get("/api/v1/sessions/missing/trace", headers=h1).status_code == 404
            trace_resp = client.get("/api/v1/sessions/s-http-1/trace", headers=h1)
            assert trace_resp.status_code == 200
            trace = trace_resp.json()
            assert trace["session"]["session_id"] == "s-http-1"
            assert trace["preferences"] == {
                "listen_only_default": True,
                "max_questions_per_turn": None,
            }
            assert len(trace["turns"]) == 1
            turn = trace["turns"][0]
            assert turn["turn_id"] == t1
            assert turn["role"] == "user"
            assert turn["input_kind"] == "user"
            assert turn["emotions"]
            assert turn["policy_frame"] is not None
            assert turn["outputs"]
            assert turn["events"]
            assert turn["deliberation"]["jobs"]
            assert turn["deliberation"]["plans"]
            assert turn["deliberation"]["strategy_selection"] is not None
            assert len(turn["deliberation"]["critic_reviews"]) == 2
            assert turn["deliberation"]["critic_reviews"][0]["result"]["verdict"] == "revise"
            assert turn["deliberation"]["critic_reviews"][1]["result"]["verdict"] == "approve"

            # Trace remains accessible after session closes.
            core.on_session_end("s-http-1", "user_exit")
            assert core.wait_idle()
            closed_trace = client.get("/api/v1/sessions/s-http-1/trace", headers=h1)
            assert closed_trace.status_code == 200
            assert closed_trace.json()["session"]["lifecycle"] == "closed"
    finally:
        server.shutdown()
        server.server_close()
        core.close()


def test_http_session_lifecycle_endpoints_and_isolation(config, store, tmp_path):
    registry = tmp_path / "device-access.json"
    cred1, cred2 = tmp_path / "d1.json", tmp_path / "d2.json"
    provision(registry, cred1, "dev-1", "u1")
    provision(registry, cred2, "dev-2", "u2")
    h1, h2 = client_headers(cred1), client_headers(cred2)

    core = CompanionCore(config, store, FakeLLM())
    server = create_api_server(core, registry, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with httpx.Client(base_url=base, timeout=5) as client:
            # Validation and memory block 404 normalization.
            assert (
                client.post("/api/v1/sessions", headers=h1, json={"wake": "yes"}).status_code == 400
            )
            assert (
                client.post("/api/v1/sessions", headers=h1, json={"session_id": ""}).status_code
                == 400
            )
            assert client.post("/api/v1/sessions", headers=h1, json={"extra": 1}).status_code == 400
            r_missing_block = client.post("/api/v1/memories/missing-mem/block", headers=h1)
            assert r_missing_block.status_code == 404
            assert r_missing_block.json() == {"error": "MEMORY_NOT_FOUND"}

            # Create session with explicit session_id + wake=True (default).
            r_create = client.post("/api/v1/sessions", headers=h1, json={"session_id": "s-life-1"})
            assert r_create.status_code == 201
            created = r_create.json()
            assert created["session"]["session_id"] == "s-life-1"
            assert created["session"]["user_key"] == "u1"
            assert created["session"]["stage"] == "explore"
            assert created["outputs"]

            # Create session with generated session_id and wake=False.
            r_gen = client.post("/api/v1/sessions", headers=h1, json={"wake": False})
            assert r_gen.status_code == 201
            gen_data = r_gen.json()
            assert gen_data["session"]["session_id"]
            assert gen_data["session"]["stage"] == "opening"
            assert gen_data["outputs"] == []

            # Duplicate session_id conflicts (same user and cross-user).
            r_dup_same = client.post(
                "/api/v1/sessions", headers=h1, json={"session_id": "s-life-1"}
            )
            assert r_dup_same.status_code == 409
            assert r_dup_same.json() == {"error": "SESSION_CONFLICT"}
            r_dup_other = client.post(
                "/api/v1/sessions", headers=h2, json={"session_id": "s-life-1"}
            )
            assert r_dup_other.status_code == 409
            assert r_dup_other.json() == {"error": "SESSION_CONFLICT"}

            # Cross-user 404 isolation on /turns and /end.
            assert (
                client.post(
                    "/api/v1/sessions/s-life-1/turns", headers=h2, json={"text": "hello"}
                ).status_code
                == 404
            )
            assert (
                client.post(
                    "/api/v1/sessions/s-life-1/end", headers=h2, json={"reason": "user_exit"}
                ).status_code
                == 404
            )
            assert (
                client.post(
                    "/api/v1/sessions/missing/turns", headers=h1, json={"text": "hello"}
                ).status_code
                == 404
            )
            assert client.post("/api/v1/sessions/missing/end", headers=h1).status_code == 404

            # Invalid turn body -> 400 INVALID_REQUEST.
            assert (
                client.post("/api/v1/sessions/s-life-1/turns", headers=h1, json={}).status_code
                == 400
            )
            assert (
                client.post(
                    "/api/v1/sessions/s-life-1/turns", headers=h1, json={"text": "   "}
                ).status_code
                == 400
            )

            # Valid turn -> 200 with turn_id, outputs, session, latest_policy.
            r_turn = client.post(
                "/api/v1/sessions/s-life-1/turns",
                headers=h1,
                json={"text": "我不是难过，只是有点紧张", "emotion": "SAD", "events": []},
            )
            assert r_turn.status_code == 200
            turn_data = r_turn.json()
            assert isinstance(turn_data["turn_id"], int)
            assert turn_data["outputs"]
            assert turn_data["session"]["user_turns"] == 1
            assert turn_data["latest_policy"]["emotions"]
            assert core.wait_idle()

            # Invalid end body -> 400.
            assert (
                client.post(
                    "/api/v1/sessions/s-life-1/end", headers=h1, json={"reason": "bad"}
                ).status_code
                == 400
            )

            # End session -> 200; repeated /end remains idempotent; /turns returns 404; /sessions returns 409.
            r_end = client.post(
                "/api/v1/sessions/s-life-1/end", headers=h1, json={"reason": "user_exit"}
            )
            assert r_end.status_code == 200
            assert r_end.json() == {"ended": True, "session_id": "s-life-1"}
            assert core.wait_idle()

            r_end_again = client.post("/api/v1/sessions/s-life-1/end", headers=h1)
            assert r_end_again.status_code == 200
            assert r_end_again.json() == {"ended": True, "session_id": "s-life-1"}

            assert (
                client.post(
                    "/api/v1/sessions/s-life-1/turns", headers=h1, json={"text": "after end"}
                ).status_code
                == 404
            )
            assert (
                client.post(
                    "/api/v1/sessions", headers=h1, json={"session_id": "s-life-1"}
                ).status_code
                == 409
            )
    finally:
        server.shutdown()
        server.server_close()
        core.close()


def test_xiaozhi_runtime_http_api_cohosting(config, store, tmp_path, monkeypatch):
    class DummyTTS:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    registry = tmp_path / "device-access.json"
    cred = tmp_path / "d1.json"
    provision(registry, cred, "dev-1", "u1")
    headers = client_headers(cred)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    tts_instance = DummyTTS()
    config_dir = Path(__file__).resolve().parents[1] / "companion" / "config"
    monkeypatch.setenv("COMPANION_HTTP_API_PORT", str(port))
    monkeypatch.setenv("COMPANION_HTTP_API_HOST", "127.0.0.1")
    monkeypatch.setenv("COMPANION_HTTP_CORS_ORIGIN", "https://example.test")
    monkeypatch.setattr(xiaozhi_runtime, "validate_audio_manifest", lambda *args: None)
    monkeypatch.setattr(xiaozhi_runtime, "TTSClient", lambda cfg: tts_instance)
    monkeypatch.setattr(
        xiaozhi_runtime,
        "build_core",
        lambda cfg, db_path: CompanionCore(cfg, store, FakeLLM()),
    )
    xiaozhi_runtime._instances.clear()
    try:
        core = xiaozhi_runtime.get_core(
            {
                "project_root": str(tmp_path),
                "config_dir": str(config_dir),
                "access_file": str(registry),
            }
        )
        assert core.http_api_server is not None
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5) as client:
            health = client.get("/api/v1/health")
            assert health.status_code == 200
            assert health.headers.get("Access-Control-Allow-Origin") == "https://example.test"
            assert client.get("/api/v1/preferences", headers=headers).status_code == 200
        xiaozhi_runtime._close_instances()
        assert tts_instance.closed is True
    finally:
        xiaozhi_runtime._instances.clear()
