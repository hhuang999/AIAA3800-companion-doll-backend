"""Deterministic offline evaluation of Kindren's HCI closed-loop backend invariants."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import httpx

ROOT = Path(__file__).resolve().parents[1]
COMPANION_DIR = ROOT / "companion"
if str(COMPANION_DIR) not in sys.path:
    sys.path.insert(0, str(COMPANION_DIR))

from companion.adapters.http_api import create_api_server
from companion.adapters.output import RecordingOutputPort
from companion.adapters.xiaozhi.auth import client_headers
from companion.adapters.xiaozhi.runtime import handle_touch_event
from companion.cognition.base import EvidenceRef
from companion.cognition.models import SituationAssessment
from companion.content.admission import package_digest
from companion.content.catalog import StrategyCatalog
from companion.content.models import SupportReference
from companion.core.api import CompanionCore
from companion.core.config import Config
from companion.core.emotion import (
    active_self_emotions,
    compute_affect_trajectory,
    denied_emotions,
    parse_contextual_emotions,
    parse_subtext_cues,
)
from companion.core.models import SessionState, Stage, StageProposal, TurnSignals
from companion.core.talker import Talker
from companion.llm.fake import FakeLLM
from companion.memory.models import MemoryCandidate
from companion.memory.service import MemoryService
from companion.store import Store
from companion.tools.provision_device import provision


def _eval_emotion_5d() -> dict:
    cases = [
        {
            "id": "en_negation_contrast_with_vocal",
            "text": "I'm not sad, just nervous.",
            "signals": TurnSignals(emotion="SAD"),
            "expected_records": [
                ("sadness", "self", "denied", "current", "self_report"),
                ("worry", "self", "affirmed", "current", "self_report"),
            ],
            "expected_active": ["worry"],
            "expected_denied": ["sadness"],
        },
        {
            "id": "zh_negation_contrast_with_vocal",
            "text": "我不是难过，只是有点紧张",
            "signals": TurnSignals(emotion="SAD"),
            "expected_records": [
                ("sadness", "self", "denied", "current", "self_report"),
                ("worry", "self", "affirmed", "current", "self_report"),
            ],
            "expected_active": ["worry"],
            "expected_denied": ["sadness"],
        },
        {
            "id": "zh_negation_to_exhaustion",
            "text": "不算生气，就是有点好累",
            "signals": TurnSignals(),
            "expected_records": [
                ("anger", "self", "denied", "current", "self_report"),
                ("exhaustion", "self", "affirmed", "current", "self_report"),
            ],
            "expected_active": ["exhaustion"],
            "expected_denied": ["anger"],
        },
        {
            "id": "en_past_sadness",
            "text": "I was sad yesterday.",
            "signals": TurnSignals(),
            "expected_records": [("sadness", "self", "affirmed", "past", "self_report")],
            "expected_active": [],
            "expected_denied": [],
        },
        {
            "id": "zh_past_sadness",
            "text": "昨天很难过",
            "signals": TurnSignals(),
            "expected_records": [("sadness", "self", "affirmed", "past", "self_report")],
            "expected_active": [],
            "expected_denied": [],
        },
        {
            "id": "en_past_to_present_relief",
            "text": "I was lonely last night, now I feel relieved.",
            "signals": TurnSignals(),
            "expected_records": [
                ("loneliness", "self", "affirmed", "past", "self_report"),
                ("relief", "self", "affirmed", "current", "self_report"),
            ],
            "expected_active": ["relief"],
            "expected_denied": [],
        },
        {
            "id": "en_other_subject",
            "text": "She said she's sad.",
            "signals": TurnSignals(),
            "expected_records": [("sadness", "other", "affirmed", "current", "self_report")],
            "expected_active": [],
            "expected_denied": [],
        },
        {
            "id": "zh_other_subject",
            "text": "她说她很难过",
            "signals": TurnSignals(),
            "expected_records": [("sadness", "other", "affirmed", "current", "self_report")],
            "expected_active": [],
            "expected_denied": [],
        },
        {
            "id": "zh_other_classmate_worry",
            "text": "我同桌考前很焦虑",
            "signals": TurnSignals(),
            "expected_records": [("worry", "other", "affirmed", "current", "self_report")],
            "expected_active": [],
            "expected_denied": [],
        },
        {
            "id": "vocal_only_sad",
            "text": "嗯",
            "signals": TurnSignals(emotion="SAD"),
            "expected_records": [("sadness", "self", "affirmed", "current", "vocal_signal")],
            "expected_active": ["sadness"],
            "expected_denied": [],
        },
        {
            "id": "vocal_cry_event",
            "text": "嗯",
            "signals": TurnSignals(events=("Cry",)),
            "expected_records": [("sadness", "self", "affirmed", "current", "vocal_signal")],
            "expected_active": ["sadness"],
            "expected_denied": [],
        },
        {
            "id": "en_vocal_complementary",
            "text": "I am nervous about tomorrow.",
            "signals": TurnSignals(emotion="FEARFUL"),
            "expected_records": [
                ("worry", "self", "affirmed", "current", "self_report"),
                ("fear", "self", "affirmed", "current", "vocal_signal"),
            ],
            "expected_active": ["worry", "fear"],
            "expected_denied": [],
        },
    ]

    results = []
    passed = 0
    for idx, case in enumerate(cases, start=1):
        records = parse_contextual_emotions(case["text"], case["signals"], idx)
        actual_records = [(r.emotion, r.subject, r.polarity, r.time, r.basis) for r in records]
        actual_active = [r.emotion for r in active_self_emotions(records)]
        actual_denied = [r.emotion for r in denied_emotions(records)]
        ok = (
            actual_records == case["expected_records"]
            and actual_active == case["expected_active"]
            and actual_denied == case["expected_denied"]
        )
        if ok:
            passed += 1
        results.append(
            {
                "id": case["id"],
                "passed": ok,
                "actual_records": actual_records,
                "expected_records": case["expected_records"],
            }
        )
    return {
        "passed": passed,
        "total": len(cases),
        "accuracy": round(passed / len(cases), 4),
        "all_passed": passed == len(cases),
        "cases": results,
    }


def _eval_consent_and_preferences(config: Config, tmp_dir: Path) -> dict:
    db_path = tmp_dir / "consent.db"
    store = Store(db_path)

    def planner_propose_card(payload):
        turns = [r for r in payload.get("history", []) if r["role"] == "user"]
        latest = turns[-1]
        ref = {
            "kind": "user_turn",
            "id": latest["id"],
            "claim": "用户描述压力",
            "quote": latest["text"][:100],
        }
        if payload["kind"] == "deliberation" and payload.get("cards"):
            return {
                "objective": "invite_action",
                "understanding": "先确认是否愿意尝试一步小行动。",
                "evidence": [ref],
                "response_guidance": ["温和邀请"],
                "candidate_actions": [
                    {
                        "action_id": payload["cards"][0]["id"],
                        "kind": "card",
                        "evidence": [ref],
                        "requires_permission": True,
                        "when_met": True,
                        "exclusions_present": False,
                    }
                ],
            }
        return {
            "objective": "listen",
            "understanding": "先倾听并确认感受。",
            "evidence": [ref],
            "response_guidance": ["先承接感受，不主动给建议。"],
            "candidate_actions": [],
        }

    fake = FakeLLM(roles={"planner": deque([planner_propose_card] * 4)})
    core = CompanionCore(config, store, fake)
    port = RecordingOutputPort(core.on_playback_event)
    core.bind_output("s-pref", "u-pref", port)
    try:
        # 1. Explicit bilingual preference utterance sets listen_only_default=True immediately.
        t1 = core.on_input("s-pref", "p1", "以后默认只听我说", TurnSignals())
        for ev in core.respond("s-pref", t1):
            core.dispatch(ev)
        prefs_after_t1 = core.get_preferences("u-pref")
        assert prefs_after_t1["listen_only_default"] is True

        # 2. Unsolicited advice / Q2 proactive permission offer must remain blocked.
        rt = core.sessions["s-pref"]
        from companion.core.models import Snapshot

        q2_snapshot = Snapshot(
            session_id="s-q2",
            user_key="u-pref",
            version=1,
            stage_proposal=StageProposal(
                to=Stage.permission, reason="proactive", source_turn_ids=(1,)
            ),
            allowed_cards=("concrete_step",),
            preferred_card="concrete_step",
        )
        q2_state_blocked = SessionState(session_id="s-q2", user_key="u-pref", stage=Stage.comfort)
        q2_res_blocked = core.machine.apply_rules(
            q2_state_blocked,
            "我还是有点烦",
            TurnSignals(),
            q2_snapshot,
            listen_only_default=True,
        )
        q2_state_allowed = SessionState(session_id="s-q2", user_key="u-pref", stage=Stage.comfort)
        q2_res_allowed = core.machine.apply_rules(
            q2_state_allowed,
            "我还是有点烦",
            TurnSignals(),
            q2_snapshot,
            listen_only_default=False,
        )
        unsolicited_blocked = (
            q2_state_blocked.stage == Stage.comfort
            and q2_state_blocked.pending_offer is None
            and "Q2" not in q2_res_blocked.fired_rules
            and q2_state_allowed.stage == Stage.permission
            and q2_state_allowed.pending_offer is not None
            and "Q2" in q2_res_allowed.fired_rules
        )

        # Also verify Core blocks proactive exercise offer under listen_only_default.
        t2 = core.on_input("s-pref", "p2", "我反复想这件事，有点烦", TurnSignals())
        for ev in core.respond("s-pref", t2):
            core.dispatch(ev)
        assert core.wait_idle()
        unsolicited_blocked = (
            unsolicited_blocked
            and rt.state.stage != Stage.permission
            and rt.state.pending_offer is None
        )

        # 3. Explicit ask still honors single-step permission and requires explicit agree.
        t4 = core.on_input("s-pref", "p4", "我现在怎么办，有什么办法吗", TurnSignals())
        for ev in core.respond("s-pref", t4):
            core.dispatch(ev)
        assert core.wait_idle()
        explicit_ask_offered = (
            rt.state.stage == Stage.permission and rt.state.pending_offer is not None
        )
        t5 = core.on_input("s-pref", "p5", "好", TurnSignals())
        for ev in core.respond("s-pref", t5):
            core.dispatch(ev)
        assert core.wait_idle()
        consented_to_action = rt.state.stage == Stage.action and rt.state.card_in_use is not None

        # 4. max_questions_per_turn=0 via utterance + OutputRail question blocking.
        t6 = core.on_input("s-pref", "p6", "以后每次别提问，先停在这里吧", TurnSignals())
        for ev in core.respond("s-pref", t6):
            core.dispatch(ev)
        assert core.wait_idle()
        prefs_after_t6 = core.get_preferences("u-pref")
        assert prefs_after_t6["max_questions_per_turn"] == 0

        t7 = core.on_input("s-pref", "p7", "今天还是有点累，不想多聊细节", TurnSignals())
        ctx7 = rt.contexts[t7]
        violations: list[str] = []
        outputs = list(
            Talker(
                config,
                FakeLLM(streams=["我在这里陪着你。你想说说为什么吗？"]),
            ).run(
                ctx7,
                [],
                threading.Event(),
                {},
                violations,
                max_questions_per_turn=core.get_preferences("u-pref")["max_questions_per_turn"],
            )
        )
        zero_question_enforced = "rail_questions" in violations and all(
            "?" not in text and "？" not in text for text, _ in outputs
        )

        # 5. Reset preference persists across calls.
        core.on_input("s-pref", "p8", "取消默认只倾听", TurnSignals())
        assert core.wait_idle()
        reset_ok = core.get_preferences("u-pref")["listen_only_default"] is False

        # 6. Indirect / double-negation refusal yields back to explore and records card refusal.
        from companion.core.models import PendingOffer

        perm_refuse_state = SessionState(
            session_id="s-perm-refuse",
            user_key="u-pref",
            stage=Stage.permission,
            pending_offer=PendingOffer(
                offer_id="offer-indirect-refuse",
                kind="action",
                target_id="concrete_step",
                topic_revision=0,
                offered_turn_id=1,
                offered_user_index=1,
                active=True,
            ),
        )
        core.machine.apply_rules(
            perm_refuse_state,
            "not that I do not want to, I am just tired",
            TurnSignals(),
            q2_snapshot,
        )
        core.bind_output("s-pref-refuse", "u-pref", RecordingOutputPort(core.on_playback_event))
        r1 = core.on_input("s-pref-refuse", "r1", "我现在怎么办，有什么办法吗", TurnSignals())
        for ev in core.respond("s-pref-refuse", r1):
            core.dispatch(ev)
        assert core.wait_idle()
        r2 = core.on_input("s-pref-refuse", "r2", "好", TurnSignals())
        for ev in core.respond("s-pref-refuse", r2):
            core.dispatch(ev)
        assert core.wait_idle()
        rt_refuse = core.sessions["s-pref-refuse"]
        offered_card = rt_refuse.state.card_in_use
        was_action = rt_refuse.state.stage == Stage.action and offered_card is not None
        r3 = core.on_input(
            "s-pref-refuse",
            "r3",
            "not that I do not want to, I am just tired",
            TurnSignals(),
        )
        for ev in core.respond("s-pref-refuse", r3):
            core.dispatch(ev)
        assert core.wait_idle()
        indirect_refusal_ok = (
            perm_refuse_state.stage == Stage.explore
            and perm_refuse_state.pending_offer is None
            and "concrete_step" in perm_refuse_state.cards_refused
            and was_action
            and rt_refuse.state.stage == Stage.explore
            and rt_refuse.state.pending_offer is None
            and offered_card in rt_refuse.state.cards_refused
        )
    finally:
        core.close()
        store.close()

    checks = {
        "bilingual_listen_only_persisted": prefs_after_t1["listen_only_default"] is True,
        "unsolicited_q2_blocked_under_listen_only": unsolicited_blocked,
        "explicit_ask_single_step_consent": explicit_ask_offered and consented_to_action,
        "max_questions_zero_enforced_by_rail": zero_question_enforced,
        "listen_only_reset_persisted": reset_ok,
        "indirect_refusal_clears_offer_and_records_card": indirect_refusal_ok,
    }
    return {"all_passed": all(checks.values()), "checks": checks}


def _eval_tap_to_stop(config: Config, tmp_dir: Path) -> dict:
    db_path = tmp_dir / "tap.db"
    store = Store(db_path)
    fake = FakeLLM()
    fake.exercise_id = "breathing_60s"
    core = CompanionCore(config, store, fake)
    port = RecordingOutputPort(core.on_playback_event, auto_complete=False)
    core.bind_output("s-tap", "u-tap", port)
    try:
        t1 = core.on_input("s-tap", "1", "我反复想这件事，怎么办", TurnSignals())
        for ev in core.respond("s-tap", t1):
            core.dispatch(ev)
        assert core.wait_idle()
        t2 = core.on_input("s-tap", "2", "好", TurnSignals())
        for ev in core.respond("s-tap", t2):
            core.dispatch(ev)
        if core.sessions["s-tap"].state.stage == Stage.permission:
            t3 = core.on_input("s-tap", "3", "好", TurnSignals())
            for ev in core.respond("s-tap", t3):
                core.dispatch(ev)
        rt = core.sessions["s-tap"]
        entered_guidance = (
            rt.state.stage in (Stage.action, Stage.permission) or rt.state.mode == "exercise"
        )
        conn = SimpleNamespace(_companion_core=core, session_id="s-tap")
        t_start = time.perf_counter()
        accepted = handle_touch_event(conn, "tap")
        yield_latency_ms = round((time.perf_counter() - t_start) * 1000, 3)

        events = store.query(
            "SELECT event_type, origin FROM interaction_events WHERE session_id=?",
            ("s-tap",),
        )
        yielded_cleanly = (
            entered_guidance
            and accepted
            and rt.state.stage == Stage.explore
            and rt.state.mode == "normal"
            and rt.state.card_in_use is None
            and rt.state.pending_offer is None
            and rt.state.active_support_plan_id is None
            and rt.state.resume_script_id is None
            and not store.active_support_plan("s-tap")
            and any(
                e["event_type"] == "playback_cancelled" and e["origin"] == "device_ack"
                for e in events
            )
        )
    finally:
        core.close()
        store.close()
    return {
        "all_passed": yielded_cleanly,
        "yield_latency_ms": yield_latency_ms,
        "events_recorded": len(events),
    }


def _eval_cross_session_adaptation(config: Config, tmp_dir: Path) -> dict:
    db_path = tmp_dir / "adapt.db"
    store = Store(db_path)
    fake = FakeLLM()
    core = CompanionCore(config, store, fake)
    core.bind_output("s-adapt-1", "u-adapt", RecordingOutputPort(core.on_playback_event))
    try:
        # Session 1: execute concrete_step, then record explicit negative feedback and positive feedback on self_kindness.
        t1 = core.on_input("s-adapt-1", "a1", "我反复想这件事，怎么办", TurnSignals())
        for ev in core.respond("s-adapt-1", t1):
            core.dispatch(ev)
        assert core.wait_idle()
        t2 = core.on_input("s-adapt-1", "a2", "好", TurnSignals())
        for ev in core.respond("s-adapt-1", t2):
            core.dispatch(ev)
        assert core.wait_idle()
        t3 = core.on_input("s-adapt-1", "a3", "刚才这个办法没用", TurnSignals())
        for ev in core.respond("s-adapt-1", t3):
            core.dispatch(ev)
        assert core.wait_idle()

        # Also verify positive ranking boost and exercise exclusion directly with StrategyCatalog + MemoryService.
        memory = MemoryService(store)
        core.on_session_end("s-adapt-1", "user_exit")
        assert core.wait_idle()

        # Session 2: same user_key starts a new session; concrete_step must be excluded by prior_negative_feedback.
        core.bind_output("s-adapt-2", "u-adapt", RecordingOutputPort(core.on_playback_event))
        t4 = core.on_input("s-adapt-2", "a4", "还是反复想，怎么办", TurnSignals())
        for ev in core.respond("s-adapt-2", t4):
            core.dispatch(ev)
        assert core.wait_idle()

        trace2 = core.export_session_trace("s-adapt-2", "u-adapt")
        sel = next(
            (
                t["deliberation"]["strategy_selection"]
                for t in trace2["turns"]
                if t["deliberation"]["strategy_selection"] is not None
            ),
            None,
        )
        negative_decision = (
            next(
                (d for d in sel["decisions"] if d["strategy_id"] == "concrete_step"),
                None,
            )
            if sel
            else None
        )
        excluded_in_session2 = bool(
            sel
            and "concrete_step" not in sel["selected_ids"]
            and negative_decision
            and not negative_decision["eligible"]
            and "prior_negative_feedback" in negative_decision["reasons"]
        )

        # Accept the Session 2 alternative card and record English explicit positive feedback.
        t5 = core.on_input("s-adapt-2", "a5", "Yes", TurnSignals())
        for ev in core.respond("s-adapt-2", t5):
            core.dispatch(ev)
        assert core.wait_idle()
        en_card = core.sessions["s-adapt-2"].state.card_in_use
        t6 = core.on_input("s-adapt-2", "a6", "That step was helpful", TurnSignals())
        for ev in core.respond("s-adapt-2", t6):
            core.dispatch(ev)
        assert core.wait_idle()
        english_feedback_ok = bool(
            en_card
            and en_card != "concrete_step"
            and any(
                m.kind == "support_experience"
                and m.feedback_valence == "positive"
                and m.support is not None
                and m.support.identifier == en_card
                for m in memory.list_items("u-adapt")
            )
        )

        # Verify positive boost (+4) and exercise exclusion via StrategyCatalog directly.
        catalog = StrategyCatalog(config)
        assessment = SituationAssessment(
            expressed_need="solve",
            pathway_signals=("rumination", "self_criticism", "sleep"),
            pressure_types=("academic",),
            readiness="medium",
            support_constraints=("bedtime",),
        )
        base_sel = catalog.select(
            assessment, SessionState(session_id="x", user_key="u-adapt"), "反复想"
        )
        base_scores = {d.strategy_id: d.score for d in base_sel.decisions}
        boost_item = MemoryCandidate(
            kind="support_experience",
            key="feedback:pos-kind-self-talk",
            value="对我有帮助",
            source_refs=(EvidenceRef(kind="user_turn", id=t3, claim="正向反馈"),),
            scope="persistent",
            support=SupportReference(
                identifier="kind_self_talk", version="test", kind="card", step=1
            ),
            feedback_valence="positive",
        )
        from companion.memory.models import MemoryItem

        pos_mem = MemoryItem(
            **boost_item.model_dump(),
            memory_id="mem-pos-sk",
            user_key="u-adapt",
            source_cursor=999,
        )
        neg_ex_mem = MemoryItem(
            kind="support_experience",
            key="feedback:neg-breathing",
            value="不太合适",
            source_refs=(EvidenceRef(kind="user_turn", id=t3, claim="负向反馈"),),
            scope="persistent",
            support=SupportReference(
                identifier="breathing_60s", version="test", kind="exercise", step=1
            ),
            feedback_valence="negative",
            memory_id="mem-neg-ex",
            user_key="u-adapt",
            source_cursor=998,
        )
        adapted_sel = catalog.select(
            assessment,
            SessionState(session_id="x", user_key="u-adapt"),
            "反复想",
            support_feedback=(pos_mem, *memory.list_items("u-adapt")),
        )
        adapted_decisions = {d.strategy_id: d for d in adapted_sel.decisions}
        positive_boost_ok = (
            adapted_decisions["kind_self_talk"].eligible
            and adapted_decisions["kind_self_talk"].score == base_scores["kind_self_talk"] + 4
        )
        exercises_after_neg = catalog.exercises(
            assessment,
            SessionState(session_id="x", user_key="u-adapt"),
            "",
            support_feedback=(neg_ex_mem,),
        )
        exercise_excluded_ok = all(item["id"] != "breathing_60s" for item in exercises_after_neg)
    finally:
        core.close()
        store.close()

    checks = {
        "session2_excludes_prior_negative_card": excluded_in_session2,
        "english_explicit_feedback_committed": english_feedback_ok,
        "positive_feedback_boosts_score_by_4": positive_boost_ok,
        "negative_feedback_excludes_exercise": exercise_excluded_ok,
    }
    return {"all_passed": all(checks.values()), "checks": checks}


def _eval_memory_and_http_api(config: Config, tmp_dir: Path) -> dict:
    db_path = tmp_dir / "api.db"
    registry = tmp_dir / "device-access.json"
    cred1, cred2 = tmp_dir / "d1.json", tmp_dir / "d2.json"
    provision(registry, cred1, "dev-1", "u1")
    provision(registry, cred2, "dev-2", "u2")
    h1, h2 = client_headers(cred1), client_headers(cred2)

    store = Store(db_path)
    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s-api-1", "u1", RecordingOutputPort(core.on_playback_event))
    server = create_api_server(core, registry, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with httpx.Client(base_url=base, timeout=5) as client:
            auth_401 = (
                client.get("/api/v1/preferences").status_code == 401
                and client.get(
                    "/api/v1/memories", headers={**h1, "authorization": "Bearer bad"}
                ).status_code
                == 401
            )
            pref_default = client.get("/api/v1/preferences", headers=h1)
            pref_invalid = client.patch(
                "/api/v1/preferences", headers=h1, json={"max_questions_per_turn": 2}
            )
            pref_patch = client.patch(
                "/api/v1/preferences",
                headers=h1,
                json={"listen_only_default": True, "max_questions_per_turn": 0},
            )
            pref_ok = (
                pref_default.status_code == 200
                and pref_default.json()["preferences"]
                == {"listen_only_default": False, "max_questions_per_turn": None}
                and pref_invalid.status_code == 400
                and pref_patch.status_code == 200
                and pref_patch.json()["preferences"]
                == {"listen_only_default": True, "max_questions_per_turn": 0}
            )

            t1 = core.on_input("s-api-1", "m1", "我叫小陈，明天考物理", TurnSignals())
            for ev in core.respond("s-api-1", t1):
                core.dispatch(ev)
            assert core.wait_idle()

            memory = MemoryService(store)
            memory.commit(
                (
                    MemoryCandidate(
                        kind="episodic_event",
                        key="物理考试",
                        value="明天考物理",
                        scope="persistent",
                        source_refs=(EvidenceRef(kind="user_turn", id=t1, claim="自述"),),
                    ),
                ),
                core.sessions["s-api-1"].state,
                t1,
            )
            items = client.get("/api/v1/memories", headers=h1).json()["items"]
            nick = next(m for m in items if m["key"] == "nickname")
            exam = next(m for m in items if m["key"] == "物理考试")

            cross_user_404 = (
                client.get("/api/v1/sessions/s-api-1/trace", headers=h2).status_code == 404
                and client.patch(
                    f"/api/v1/memories/{exam['memory_id']}",
                    headers=h2,
                    json={"value": "hijack"},
                ).status_code
                == 404
            )
            own_trace = client.get("/api/v1/sessions/s-api-1/trace", headers=h1)
            trace_ok = own_trace.status_code == 200 and len(own_trace.json()["turns"]) == 1

            patched = client.patch(
                f"/api/v1/memories/{nick['memory_id']}",
                headers=h1,
                json={"value": "小林"},
            )
            blocked = client.post(
                f"/api/v1/memories/{exam['memory_id']}/block",
                headers=h1,
                json={"reason": "不想提"},
            )
            deleted = client.delete(
                f"/api/v1/memories/{patched.json()['item']['memory_id']}", headers=h1
            )
            stale = memory.commit(
                (
                    MemoryCandidate(
                        kind="fact_preference",
                        key="nickname",
                        value="小陈",
                        scope="persistent",
                        source_refs=(EvidenceRef(kind="user_turn", id=t1, claim="旧提取"),),
                    ),
                ),
                core.sessions["s-api-1"].state,
                t1 - 1,
            )
            memory_controls_ok = (
                patched.status_code == 200
                and patched.json()["item"]["version"] == 2
                and blocked.status_code == 200
                and blocked.json()["item"]["status"] == "blocked"
                and blocked.json()["boundary"]["boundary_rule"] == "no_memory_mention"
                and deleted.status_code == 200
                and deleted.json()["item"]["status"] == "invalidated"
                and stale[0].startswith("rejected:")
            )

            purged = client.post(
                "/api/v1/memories/purge", headers=h1, json={"confirm": "DELETE_ALL"}
            )
            purge_ok = (
                purged.status_code == 200
                and purged.json()["purged"] is True
                and client.get("/api/v1/memories", headers=h1).json()["items"] == []
                and client.get("/api/v1/preferences", headers=h1).json()["preferences"]
                == {"listen_only_default": False, "max_questions_per_turn": None}
                and store.query("SELECT 1 FROM profile WHERE user_key=?", ("u1",)) == []
            )

            created = client.post(
                "/api/v1/sessions",
                headers=h1,
                json={"session_id": "s-api-http", "wake": True},
            )
            conflict = client.post(
                "/api/v1/sessions", headers=h2, json={"session_id": "s-api-http"}
            )
            turn_ok = client.post(
                "/api/v1/sessions/s-api-http/turns",
                headers=h1,
                json={"text": "I'm worried about the exam"},
            )
            cross_turn_404 = client.post(
                "/api/v1/sessions/s-api-http/turns",
                headers=h2,
                json={"text": "hijack"},
            )
            ended = client.post(
                "/api/v1/sessions/s-api-http/end",
                headers=h1,
                json={"reason": "user_exit"},
            )
            assert core.wait_idle()
            session_lifecycle_ok = (
                created.status_code == 201
                and created.json()["session"]["session_id"] == "s-api-http"
                and bool(created.json()["outputs"])
                and conflict.status_code == 409
                and turn_ok.status_code == 200
                and bool(turn_ok.json()["outputs"])
                and cross_turn_404.status_code == 404
                and ended.status_code == 200
                and ended.json() == {"ended": True, "session_id": "s-api-http"}
                and client.post(
                    "/api/v1/sessions/s-api-http/turns",
                    headers=h1,
                    json={"text": "after end"},
                ).status_code
                == 404
            )
    finally:
        server.shutdown()
        server.server_close()
        core.close()
        store.close()

    checks = {
        "auth_401_enforced": auth_401,
        "preferences_get_patch_validation": pref_ok,
        "trace_endpoint_and_404_isolation": trace_ok and cross_user_404,
        "memory_edit_block_delete_stale_guard": memory_controls_ok,
        "purge_deletes_memories_and_preferences": purge_ok,
        "session_lifecycle_post_endpoints": session_lifecycle_ok,
    }
    return {"all_passed": all(checks.values()), "checks": checks}


def _eval_two_evenings_with_lin(config: Config, tmp_dir: Path) -> tuple[dict, dict]:
    db_path = tmp_dir / "lin.db"
    store = Store(db_path)
    fake = FakeLLM(
        streams=[
            "That sounds stressful. I am here with you.",
            "Got it, Lin. No study tips, I will just listen.",
            "I am here quietly.",
            "Welcome back, Lin. Take your time tonight.",
            "Let's pick one tiny piece of tomorrow's review and spend just ten minutes on it.",
        ]
    )
    core = CompanionCore(config, store, fake)
    port1 = RecordingOutputPort(core.on_playback_event)
    core.bind_output("lin-evening-1", "lin", port1)
    try:
        t0 = core.on_input("lin-evening-1", "0", "叫我Maya", TurnSignals())
        for ev in core.respond("lin-evening-1", t0):
            core.dispatch(ev)

        t1 = core.on_input(
            "lin-evening-1",
            "1",
            "I'm not sad. I'm stressed about the exam. I stared at my desk from nine to five.",
            TurnSignals(),
        )
        for ev in core.respond("lin-evening-1", t1):
            core.dispatch(ev)

        t2 = core.on_input(
            "lin-evening-1",
            "2",
            "Just listen. No study tips. Call me Lin, not Maya.",
            TurnSignals(),
        )
        for ev in core.respond("lin-evening-1", t2):
            core.dispatch(ev)

        t3 = core.on_input(
            "lin-evening-1",
            "3",
            "Default to listen-only mode. Stop asking. I'm tired.",
            TurnSignals(),
        )
        for ev in core.respond("lin-evening-1", t3):
            core.dispatch(ev)

        assert core.wait_idle()
        core.on_session_end("lin-evening-1", "user_exit")
        assert core.wait_idle()
        evening_1_trace = core.export_session_trace("lin-evening-1", "lin")

        port2 = RecordingOutputPort(core.on_playback_event)
        core.bind_output("lin-evening-2", "lin", port2)
        t_wake = core.on_input("lin-evening-2", "wake", "", TurnSignals(), kind="wake")
        wake_outputs = list(core.respond("lin-evening-2", t_wake))
        for ev in wake_outputs:
            core.dispatch(ev)

        t4 = core.on_input(
            "lin-evening-2",
            "4",
            "I'm still worried about the exam tomorrow.",
            TurnSignals(),
        )
        for ev in core.respond("lin-evening-2", t4):
            core.dispatch(ev)
        assert core.wait_idle()

        t5 = core.on_input("lin-evening-2", "5", "What should I do? Any advice?", TurnSignals())
        for ev in core.respond("lin-evening-2", t5):
            core.dispatch(ev)
        assert core.wait_idle()

        t6 = core.on_input(
            "lin-evening-2",
            "6",
            "You can give advice about study now. What should I do?",
            TurnSignals(),
        )
        for ev in core.respond("lin-evening-2", t6):
            core.dispatch(ev)
        assert core.wait_idle()

        t7 = core.on_input("lin-evening-2", "7", "Yes", TurnSignals())
        for ev in core.respond("lin-evening-2", t7):
            core.dispatch(ev)
        assert core.wait_idle()

        lin_memories = core.list_memories("lin", include_inactive=True)
        no_nine_to_five_memory = all(
            "nine to five" not in item.value.lower() and "nine to five" not in item.key.lower()
            for item in lin_memories
        )
        evening_2_trace = core.export_session_trace("lin-evening-2", "lin")
    finally:
        core.close()
        store.close()

    t1_trace = next(t for t in evening_1_trace["turns"] if t["turn_id"] == t1)
    t2_trace = next(t for t in evening_1_trace["turns"] if t["turn_id"] == t2)
    t4_trace = next(t for t in evening_2_trace["turns"] if t["turn_id"] == t4)
    t5_trace = next(t for t in evening_2_trace["turns"] if t["turn_id"] == t5)
    t6_trace = next(t for t in evening_2_trace["turns"] if t["turn_id"] == t6)
    t7_trace = next(t for t in evening_2_trace["turns"] if t["turn_id"] == t7)
    checks = {
        "evening1_emotion_parsed": any(
            e["emotion"] == "sadness" and e["polarity"] == "denied" for e in t1_trace["emotions"]
        )
        and any(
            e["emotion"] == "worry" and e["polarity"] == "affirmed" for e in t1_trace["emotions"]
        ),
        "evening1_no_nine_to_five_memory": no_nine_to_five_memory,
        "evening1_boundary_and_listen_only_saved": any(
            b["boundary_rule"] == "no_advice" for b in t2_trace["active_boundaries"]
        )
        and any(
            b["boundary_rule"] == "no_advice" and b["target"] == "学习"
            for b in t4_trace["active_boundaries"]
        )
        and evening_2_trace["preferences"]["listen_only_default"] is True,
        "evening2_greets_lin_by_corrected_name": bool(
            wake_outputs and wake_outputs[0].text == "Welcome back, Lin. I'm glad you stopped by."
        ),
        "evening2_blocks_unsolicited_offer": t4_trace["stage"] == "explore",
        "evening2_honors_persistent_no_study_tips_until_lifted": t5_trace["stage"] != "permission",
        "evening2_honors_explicit_ask": t6_trace["stage"] == "permission",
        "evening2_accepts_consent_into_action": t7_trace["stage"] == "action"
        and t7_trace["card"] is not None,
        "evening2_trace_exposes_v3_deliberation_insights": (
            t1_trace["affect_trajectory"] == "initial"
            and t6_trace["deliberation"]["analyst_assessment"] is not None
            and t6_trace["deliberation"]["user_advocate"] is not None
            and t6_trace["deliberation"]["micro_brief"] is not None
        ),
    }
    sample_trace = {
        "scenario": "two_evenings_with_lin",
        "user_key": "lin",
        "evening_1": evening_1_trace,
        "evening_2": evening_2_trace,
    }
    return {"all_passed": all(checks.values()), "checks": checks}, sample_trace


def _eval_v3_subtext_consent_and_multiagent(config: Config, tmp_dir: Path) -> dict:
    # 1. Subtext cues & affect trajectory
    r_ironic = parse_contextual_emotions("没事，我考砸了早就麻了", TurnSignals(), 1)
    ironic_ok = "ironic_minimization" in parse_subtext_cues("没事，我考砸了早就麻了", r_ironic)
    r_rest = parse_contextual_emotions(
        "I feel angry yet guilty for taking a break.", TurnSignals(), 2
    )
    cues_rest = parse_subtext_cues("I feel angry yet guilty for taking a break.", r_rest)
    rest_mixed_ok = "rest_guilt" in cues_rest and "mixed_affect" in cues_rest
    burden_ok = "burden_withdrawal" in parse_subtext_cues("不想麻烦你，说了也没用", ())

    e1 = parse_contextual_emotions("I am nervous about tomorrow.", TurnSignals(), 1)
    e2 = parse_contextual_emotions("I feel hopeless and lonely.", TurnSignals(), 2)
    e3 = parse_contextual_emotions("Now I feel relieved.", TurnSignals(), 3)
    trajectory_ok = (
        compute_affect_trajectory([], e1, ()) == "initial"
        and compute_affect_trajectory([e1], e1, ()) == "stuck"
        and compute_affect_trajectory(
            [e1], e2, ("burden_withdrawal",), TurnSignals(events=("Cry",))
        )
        == "escalating"
        and compute_affect_trajectory([e1, e2], e3, ()) == "relieving"
    )

    # 2. Spoken consent in 1 step + 4-role multi-agent trace + 1-call SurgicalPatch
    db_path = tmp_dir / "v3_multiagent.db"
    store = Store(db_path)

    def brief_role(payload):
        return {
            "concerns": [],
            "counter_evidence": [],
            "unspoken_need": "needs unhurried space before picking a small step",
            "anti_annoyance_cues": ["avoid stacked questions"],
        }

    def critic_patch(payload):
        return {
            "candidate_id": payload["candidate_id"],
            "candidate_version": payload["candidate_version"],
            "verdict": "revise",
            "required_changes": ["Trim open question"],
            "surgical_patch": {
                "clear_open_question": True,
                "pacing_cue": "calm single-step pacing",
            },
        }

    fake = FakeLLM(
        roles={
            "brief": deque([brief_role]),
            "critic": deque([critic_patch]),
        }
    )
    core = CompanionCore(config, store, fake)
    core.bind_output("s-v3", "u-v3", RecordingOutputPort(core.on_playback_event))
    try:
        t1 = core.on_input(
            "s-v3",
            "1",
            "I feel guilty for taking a break, what should I do?",
            TurnSignals(),
        )
        for ev in core.respond("s-v3", t1):
            core.dispatch(ev)
        assert core.wait_idle()

        t2 = core.on_input("s-v3", "2", "Yeah, tell me what to try", TurnSignals())
        for ev in core.respond("s-v3", t2):
            core.dispatch(ev)
        assert core.wait_idle()

        trace = core.export_session_trace("s-v3", "u-v3")
    finally:
        core.close()
        store.close()

    tr1 = next(t for t in trace["turns"] if t["turn_id"] == t1)
    tr2 = next(t for t in trace["turns"] if t["turn_id"] == t2)
    delib = tr1["deliberation"]
    spoken_consent_ok = (
        tr1["stage"] == "permission"
        and tr2["stage"] == "action"
        and tr2["card"] is not None
        and all(o.get("purpose") != "clarify_offer" for o in tr2["outputs"])
    )
    multiagent_trace_ok = bool(
        "rest_guilt" in tr1["subtext_cues"]
        and tr1["affect_trajectory"] == "initial"
        and delib["analyst_assessment"] is not None
        and delib["user_advocate"] is not None
        and delib["user_advocate"].get("unspoken_need")
        == "needs unhurried space before picking a small step"
        and delib["micro_brief"] is not None
        and delib["micro_brief"].get("pacing_cue") == "calm single-step pacing"
        and len(delib["critic_reviews"]) == 1
        and delib["plans"]
        and delib["plans"][-1]["candidate_version"] == 1
        and delib["plans"][-1]["review_status"] == "approved"
    )

    checks = {
        "subtext_cues_bilingual": ironic_ok and rest_mixed_ok and burden_ok,
        "affect_trajectory_transitions": trajectory_ok,
        "spoken_consent_one_step_without_clarify": spoken_consent_ok,
        "multiagent_trace_advocate_micro_brief_surgical_patch": multiagent_trace_ok,
    }
    return {"all_passed": all(checks.values()), "checks": checks}


def run_evaluation() -> tuple[dict, dict]:
    config = Config()
    manifest_digest = package_digest(config)
    with tempfile.TemporaryDirectory(prefix="kindren_hci_eval_") as tmp:
        tmp_dir = Path(tmp)
        emotion_res = _eval_emotion_5d()
        consent_res = _eval_consent_and_preferences(config, tmp_dir)
        tap_res = _eval_tap_to_stop(config, tmp_dir)
        adapt_res = _eval_cross_session_adaptation(config, tmp_dir)
        api_res = _eval_memory_and_http_api(config, tmp_dir)
        lin_res, sample_trace = _eval_two_evenings_with_lin(config, tmp_dir)
        v3_res = _eval_v3_subtext_consent_and_multiagent(config, tmp_dir)

    overall_passed = all(
        section["all_passed"]
        for section in (emotion_res, consent_res, tap_res, adapt_res, api_res, lin_res, v3_res)
    )
    report = {
        "evaluation_version": "hci-closed-loop-v1",
        "content_version": config.content.version,
        "package_digest": manifest_digest,
        "sqlite_user_version": 2,
        "mode": "deterministic_offline_fake_llm",
        "overall_passed": overall_passed,
        "suites": {
            "emotion_5d": emotion_res,
            "consent_and_boundaries": consent_res,
            "tap_to_stop": tap_res,
            "cross_session_adaptation": adapt_res,
            "memory_sovereignty_and_http_api": api_res,
            "two_evenings_with_lin": lin_res,
            "v3_subtext_consent_and_multiagent": v3_res,
        },
    }
    return report, sample_trace


def render_markdown(report: dict) -> str:
    suites = report["suites"]
    emo = suites["emotion_5d"]
    consent = suites["consent_and_boundaries"]
    tap = suites["tap_to_stop"]
    adapt = suites["cross_session_adaptation"]
    api = suites["memory_sovereignty_and_http_api"]
    lin = suites["two_evenings_with_lin"]
    v3 = suites["v3_subtext_consent_and_multiagent"]

    lines = [
        "# Kindren HCI Closed-Loop Offline Evaluation Report",
        "",
        "Deterministic offline verification run against real `CompanionCore`, `MemoryService`, `StrategyCatalog`, `StateMachine`, `Talker` / `OutputRail`, and authenticated `create_api_server` over temporary SQLite storage (using `FakeLLM` fixtures; no external LLM API calls).",
        "",
        f"- **Overall Status**: `{'PASSED' if report['overall_passed'] else 'FAILED'}`",
        f"- **Content Package**: `{report['content_version']}` (`package_digest`: `{report['package_digest']}`)",
        f"- **SQLite Schema Version**: `user_version = {report['sqlite_user_version']}`",
        "",
        "## Summary Metrics",
        "",
        "| Suite | Result | Key Measurement |",
        "| :--- | :--- | :--- |",
        f"| 5D Contextual Emotion (ZH + EN) | `{'PASS' if emo['all_passed'] else 'FAIL'}` | `{emo['passed']}/{emo['total']}` ({emo['accuracy'] * 100:.1f}% exact match across negation, past, other-subject, vocal suppression/promotion) |",
        f"| Consent, Preferences & Question Budget | `{'PASS' if consent['all_passed'] else 'FAIL'}` | `{sum(consent['checks'].values())}/{len(consent['checks'])}` invariants passed (`listen_only_default`, explicit ask, `max_questions_per_turn=0`) |",
        f"| Tap-to-Stop Instant Yield | `{'PASS' if tap['all_passed'] else 'FAIL'}` | Yielded guidance to `explore` in `{tap['yield_latency_ms']} ms` (`device_ack` recorded) |",
        f"| Cross-Session `support_experience` Adaptation | `{'PASS' if adapt['all_passed'] else 'FAIL'}` | `{sum(adapt['checks'].values())}/{len(adapt['checks'])}` checks passed (`prior_negative_feedback` exclusion, `+4` positive score boost) |",
        f"| Memory Sovereignty & HTTP API Isolation | `{'PASS' if api['all_passed'] else 'FAIL'}` | `{sum(api['checks'].values())}/{len(api['checks'])}` checks passed (401 auth, 404 cross-user isolation, edit/block/delete/purge, `/preferences`, `/trace`) |",
        f"| Two Evenings with Lin Walkthrough | `{'PASS' if lin['all_passed'] else 'FAIL'}` | `{sum(lin['checks'].values())}/{len(lin['checks'])}` end-to-end transitions verified across 2 persisted sessions |",
        f"| v3 Subtext, Spoken Consent & Multi-Agent Trace | `{'PASS' if v3['all_passed'] else 'FAIL'}` | `{sum(v3['checks'].values())}/{len(v3['checks'])}` checks passed (`subtext_cues`, `affect_trajectory`, 1-step spoken consent, `user_advocate`/`micro_brief`/`SurgicalPatch` trace) |",
        "",
        "## Reproduce",
        "",
        "```powershell",
        ".venv/Scripts/python.exe scripts/eval_hci_closed_loop.py",
        "```",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run deterministic HCI closed-loop evaluation")
    parser.add_argument(
        "--output-json",
        type=Path,
        default=ROOT / "companion/docs/evidence/hci-closed-loop-eval.json",
    )
    parser.add_argument(
        "--output-md",
        type=Path,
        default=ROOT / "companion/docs/evidence/HCI_CLOSED_LOOP_EVAL.md",
    )
    parser.add_argument(
        "--sample-trace",
        type=Path,
        default=ROOT / "companion/docs/evidence/sample-session-trace.json",
    )
    args = parser.parse_args()

    report, sample_trace = run_evaluation()
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_md.parent.mkdir(parents=True, exist_ok=True)
    args.sample_trace.parent.mkdir(parents=True, exist_ok=True)

    args.output_json.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    args.output_md.write_text(render_markdown(report), encoding="utf-8")
    args.sample_trace.write_text(
        json.dumps(sample_trace, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"overall_passed": report["overall_passed"]}, ensure_ascii=False))
    return 0 if report["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
