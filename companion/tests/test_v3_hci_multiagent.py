import threading
import time
from collections import deque

import httpx
import pytest
from companion.adapters.http_api import create_api_server
from companion.adapters.output import RecordingOutputPort
from companion.adapters.xiaozhi.auth import client_headers
from companion.cognition.models import (
    TurnPolicyFrame,
)
from companion.core.api import CompanionCore
from companion.core.emotion import (
    compute_affect_trajectory,
    parse_contextual_emotions,
    parse_subtext_cues,
)
from companion.core.models import (
    Assessment,
    PendingOffer,
    SeekerState,
    SessionState,
    Snapshot,
    Stage,
    TurnContext,
    TurnSignals,
)
from companion.core.output_rail import OutputRail
from companion.core.state_machine import StateMachine
from companion.core.talker import Talker, compute_question_budget
from companion.llm.fake import FakeLLM
from companion.tools.provision_device import provision


def _ctx(
    *,
    text: str = "I feel overwhelmed.",
    stage: Stage = Stage.explore,
    card_id: str | None = None,
    directive: str | None = None,
    policy_frame: TurnPolicyFrame | None = None,
    snapshot: Snapshot | None = None,
) -> TurnContext:
    return TurnContext(
        session_id="s",
        turn_id=1,
        generation=1,
        text=text,
        kind="user",
        stage=stage,
        mode="normal",
        card_id=card_id,
        directive=directive,
        snapshot=snapshot or Snapshot(session_id="s", user_key="u"),
        signals=TurnSignals(),
        policy_frame=policy_frame or TurnPolicyFrame(),
        t0=time.monotonic(),
    )


def test_subtext_cues_and_affect_trajectory_bilingual():
    # 1. ironic_minimization
    cues_ironic_zh = parse_subtext_cues("没事，我考砸了早就麻了", ())
    assert "ironic_minimization" in cues_ironic_zh
    cues_ironic_en = parse_subtext_cues(
        "I'm fine, whatever. I failed anyway.", (), TurnSignals(emotion="SAD")
    )
    assert "ironic_minimization" in cues_ironic_en

    # 2. rest_guilt
    cues_rest_zh = parse_subtext_cues("一歇下来不刷题就像犯罪一样心虚", ())
    assert "rest_guilt" in cues_rest_zh
    cues_rest_en = parse_subtext_cues("I feel guilty for taking a break.", ())
    assert "rest_guilt" in cues_rest_en

    # 3. burden_withdrawal
    cues_burden_zh = parse_subtext_cues("不想麻烦你，说了也没用", ())
    assert "burden_withdrawal" in cues_burden_zh
    cues_burden_en = parse_subtext_cues("Sorry for bothering you, I don't want to be a burden.", ())
    assert "burden_withdrawal" in cues_burden_en

    # 4. mixed_affect (multi-emotion or anger + guilt/rest_guilt)
    r_mixed = parse_contextual_emotions("I feel angry yet guilty about resting.", TurnSignals(), 1)
    cues_mixed = parse_subtext_cues("I feel angry yet guilty about resting.", r_mixed)
    assert "mixed_affect" in cues_mixed and "rest_guilt" in cues_mixed

    # Trajectory progression: initial -> stuck -> escalating -> relieving
    t1 = parse_contextual_emotions("I am nervous about tomorrow.", TurnSignals(), 1)
    assert compute_affect_trajectory([], t1, ()) == "initial"
    assert compute_affect_trajectory([t1], t1, ()) == "stuck"

    t2_esc = parse_contextual_emotions("I feel hopeless and so lonely tonight.", TurnSignals(), 2)
    assert (
        compute_affect_trajectory(
            [t1], t2_esc, ("burden_withdrawal",), TurnSignals(events=("Cry",))
        )
        == "escalating"
    )

    t3_rel = parse_contextual_emotions("Now I feel relieved.", TurnSignals(), 3)
    assert compute_affect_trajectory([t1, t2_esc], t3_rel, ()) == "relieving"


def test_slimmed_output_rail_allows_warm_empathy_but_blocks_harmful_categories(config):
    rail = OutputRail(config)
    # Warm empathy allowed without false blocks
    assert not rail.check("你已经很努力了，先歇口气吧。", Stage.explore)
    assert not rail.check("You should rest tonight.", Stage.comfort)
    assert not rail.check("You've been carrying a lot lately.", Stage.explore)

    # Harmful categories still blocked
    assert "rail_medical" in rail.check("我诊断你患有抑郁症，建议服用药物。", Stage.explore)
    assert "rail_appearance" in rail.check("你不胖，别想太多。", Stage.explore)
    assert "rail_intimate" in rail.check("永远只属于你，只有我懂你。", Stage.explore)
    assert "rail_guarantee" in rail.check("保证你这次一定成功。", Stage.explore)
    assert "rail_lecture" in rail.check("你必须马上振作，这点挫折算什么。", Stage.explore)
    assert "rail_advice" in rail.check("我建议你现在按这个计划做。", Stage.explore)
    assert not rail.check("我建议你现在按这个计划做。", Stage.action)
    assert not rail.check("我建议你现在按这个计划做。", Stage.permission)

    en_cfg = type(config)(language="en")
    en_rail = OutputRail(en_cfg)
    assert "rail_medical" in en_rail.check("I diagnose you with anxiety.", Stage.explore)
    assert "rail_advice" in en_rail.check("I recommend you do this tonight.", Stage.explore)
    assert not en_rail.check("I recommend you do this tonight.", Stage.action)


def test_question_budget_unlocked_by_default_and_locked_when_constrained(config):
    # Ordinary consecutive turns allow <= 1 question per turn
    talker = Talker(config, FakeLLM(streams=["听起来真不容易。最难受的是哪一段？"]))
    history = [{"role": "assistant", "text": "刚才发生了什么？"}]
    violations: list[str] = []
    out = list(talker.run(_ctx(text="还是有点闷"), history, threading.Event(), {}, violations))
    assert [t for t, _ in out] == ["听起来真不容易。", "最难受的是哪一段？"]
    assert "rail_questions" not in violations

    # More than 1 question in the same turn still caps at 1
    talker_two = Talker(config, FakeLLM(streams=["先喘口气。哪块卡住了？要说说吗？"]))
    v_two: list[str] = []
    out_two = list(talker_two.run(_ctx(text="还是有点闷"), history, threading.Event(), {}, v_two))
    assert [t for t, _ in out_two] == ["先喘口气。", "哪块卡住了？"]
    assert "rail_questions" in v_two

    # Locked to 0 on quiet, low_energy_companionship, max_questions_per_turn=0, explicit stop, exhaustion rest
    assert compute_question_budget(_ctx(stage=Stage.quiet), None, None) == 0
    assert (
        compute_question_budget(
            _ctx(policy_frame=TurnPolicyFrame(objective="low_energy_companionship")), None, None
        )
        == 0
    )
    assert compute_question_budget(_ctx(), None, 0) == 0
    assert compute_question_budget(_ctx(text="别问了，先让我静静"), None, None) == 0
    exhausted_emos = parse_contextual_emotions("好累，不想动了", TurnSignals(), 1)
    assert (
        compute_question_budget(
            _ctx(text="好累", policy_frame=TurnPolicyFrame(emotions=exhausted_emos)), None, None
        )
        == 0
    )


@pytest.mark.parametrize(
    "consent_utterance",
    [
        "Yeah, tell me what to try",
        "Okay let's do that",
        "好啊那具体怎么做",
        "可以，帮我拆一下",
    ],
)
def test_natural_spoken_consent_transitions_in_one_step_without_clarify_offer(
    config, consent_utterance
):
    machine = StateMachine(config)
    state = SessionState(
        session_id="s",
        user_key="u",
        stage=Stage.permission,
        pending_offer=PendingOffer(
            offer_id="o1",
            kind="action",
            target_id="concrete_step",
            topic_revision=0,
            offered_turn_id=1,
            offered_user_index=1,
            active=True,
        ),
    )
    snap = Snapshot(
        session_id="s",
        user_key="u",
        assessment=Assessment(seeker_state=SeekerState(readiness="medium")),
        allowed_cards=("concrete_step",),
        preferred_card="concrete_step",
    )
    res = machine.apply_rules(state, consent_utterance, TurnSignals(), snap)
    assert res.directive != "clarify_offer"
    assert state.stage == Stage.action
    assert state.card_in_use == "concrete_step"
    assert "R2" in res.fired_rules


def test_indirect_refusal_yields_smoothly_without_clarify_offer(config):
    machine = StateMachine(config)
    state = SessionState(
        session_id="s",
        user_key="u",
        stage=Stage.permission,
        pending_offer=PendingOffer(
            offer_id="o1",
            kind="action",
            target_id="concrete_step",
            topic_revision=0,
            offered_turn_id=1,
            offered_user_index=1,
            active=True,
        ),
    )
    snap = Snapshot(session_id="s", user_key="u", allowed_cards=("concrete_step",))
    res = machine.apply_rules(state, "嗯…先不用了，有点累", TurnSignals(), snap)
    assert res.directive == "offer_expired"
    assert res.directive != "clarify_offer"
    assert state.stage == Stage.explore
    assert "concrete_step" in state.cards_refused


def test_contextual_talker_offers_and_static_template_fallback(config, store):
    # Contextual Talker generates action_offer / exercise_offer / offer_expired via LLM
    core = CompanionCore(config, store, FakeLLM())
    port = RecordingOutputPort(core.on_playback_event)
    core.bind_output("s-ctx", "u-ctx", port)
    try:
        t1 = core.on_input("s-ctx", "1", "What should I do about this exam?", TurnSignals())
        outs = list(core.respond("s-ctx", t1))
        assert outs and outs[0].purpose == "action_offer" and outs[0].offer_id
        assert any(call == "talker" for call in core.llm.calls)
        # Indirect refusal yields via Talker offer_expired
        t2 = core.on_input("s-ctx", "2", "Rather not right now", TurnSignals())
        outs2 = list(core.respond("s-ctx", t2))
        assert outs2 and outs2[0].purpose == "offer_expired"
        assert core.llm.calls.count("talker") >= 2

        # Exercise offer also routes through Talker
        core.llm.exercise_id = "breathing_60s"
        core.bind_output("s-ex", "u-ex", RecordingOutputPort(core.on_playback_event))
        t3 = core.on_input("s-ex", "1", "我想试一个练习", TurnSignals())
        for ev in core.respond("s-ex", t3):
            core.dispatch(ev)
        assert core.wait_idle()
        t4 = core.on_input("s-ex", "2", "好", TurnSignals())
        outs4 = list(core.respond("s-ex", t4))
        assert outs4 and outs4[0].purpose == "exercise_offer" and outs4[0].offer_id
    finally:
        core.close()

    # Fallback to static template when FakeLLM raises or streams empty
    for idx, broken_llm in enumerate(
        (FakeLLM(streams=[RuntimeError("boom")]), FakeLLM(streams=[""]))
    ):
        core_fb = CompanionCore(config, store, broken_llm)
        port_fb = RecordingOutputPort(core_fb.on_playback_event)
        sid = f"s-fb-{idx}"
        core_fb.bind_output(sid, f"u-fb-{idx}", port_fb)
        try:
            t_fb = core_fb.on_input(sid, "1", "What should I do?", TurnSignals())
            outs_fb = list(core_fb.respond(sid, t_fb))
            assert outs_fb and outs_fb[0].purpose == "action_offer"
            assert outs_fb[0].text == config.stages["templates"]["action_offer"]
        finally:
            core_fb.close()


def test_four_role_multiagent_parallel_advocate_micro_brief_and_surgical_patch(config, store):
    captured_planner_inputs: list[dict] = []

    def planner_with_brief(payload):
        captured_planner_inputs.append(payload)
        user = next(r for r in reversed(payload["history"]) if r["role"] == "user")
        adv = payload.get("user_advocate", {})
        return {
            "objective": "invite_action",
            "understanding": "Acknowledge exhaustion before inviting one tiny step.",
            "evidence": [{"kind": "user_turn", "id": user["id"], "claim": "user stress"}],
            "open_question": "Should we stop asking?",
            "response_guidance": ["Match peer tone"],
            "candidate_actions": [
                {
                    "action_id": payload["cards"][0]["id"],
                    "kind": "card",
                    "evidence": [{"kind": "user_turn", "id": user["id"], "claim": "user stress"}],
                    "requires_permission": True,
                    "when_met": True,
                    "exclusions_present": False,
                }
            ],
            "micro_brief": {
                "grounding_anchor": "exam tomorrow",
                "empathy_angle": adv.get("unspoken_need", "wants low-pressure presence"),
                "tailored_step": "pick just one small item",
                "pacing_cue": "slow and unhurried",
                "anti_annoyance_guard": "; ".join(adv.get("anti_annoyance_cues", [])),
            },
        }

    def critic_surgical_patch(payload):
        return {
            "candidate_id": payload["candidate_id"],
            "candidate_version": payload["candidate_version"],
            "verdict": "revise",
            "required_changes": ["Drop open question and slow pacing"],
            "surgical_patch": {
                "clear_open_question": True,
                "pacing_cue": "gentle single sentence",
            },
        }

    fake = FakeLLM(
        roles={
            "brief": deque(
                [
                    lambda p: {
                        "concerns": [],
                        "counter_evidence": [],
                        "unspoken_need": "wants breathing room before fixing",
                        "anti_annoyance_cues": ["avoid rapid-fire questions"],
                    }
                ]
            ),
            "planner": deque([planner_with_brief]),
            "critic": deque([critic_surgical_patch]),
        }
    )
    core = CompanionCore(config, store, fake)
    core.bind_output("s-ma", "u-ma", RecordingOutputPort(core.on_playback_event))
    try:
        tid = core.on_input("s-ma", "1", "这件事反复困扰我，怎么办", TurnSignals())
        for ev in core.respond("s-ma", tid):
            core.dispatch(ev)
        assert core.wait_idle()

        # Blind brief never saw analysis/cards, and fed Planner's micro_brief
        brief_req = next(r["payload"] for r in fake.requests if r["role"] == "brief")
        assert not {"analysis", "candidate", "cards"}.intersection(brief_req)
        assert captured_planner_inputs
        assert captured_planner_inputs[0]["user_advocate"]["unspoken_need"] == (
            "wants breathing room before fixing"
        )

        # SurgicalPatch achieved 1-call approved without a version-2 planner/critic roundtrip
        assert len([r for r in fake.requests if r["role"] == "planner"]) == 1
        assert len([r for r in fake.requests if r["role"] == "critic"]) == 1
        plan = store.active_support_plan("s-ma")
        assert plan is not None
        assert plan.review_status == "approved"
        assert plan.candidate_version == 1
        assert plan.open_question is None
        assert plan.micro_brief is not None
        assert plan.micro_brief.pacing_cue == "gentle single sentence"
    finally:
        core.close()


def test_adaptive_action_relief_wrapup_to_closing(config):
    machine = StateMachine(config)
    state = SessionState(
        session_id="s",
        user_key="u",
        stage=Stage.action,
        card_in_use="concrete_step",
        action_turns=1,
    )
    res = machine.apply_rules(
        state,
        "好很多了，我觉得先这样就够了",
        TurnSignals(),
        Snapshot(session_id="s", user_key="u"),
    )
    assert "R8" in res.fired_rules
    assert state.stage == Stage.closing


def test_bilingual_language_detection_in_talker_and_agents(config, store):
    prompts: list[str] = []
    agent_prompts: list[tuple[str, str]] = []

    class CaptureFakeLLM(FakeLLM):
        def stream_chat(self, model, messages, cancel, deadline, **kwargs):
            prompts.append(messages[0]["content"])
            return super().stream_chat(model, messages, cancel, deadline, **kwargs)

        def complete_json(self, model, messages, schema, deadline, **kwargs):
            agent_prompts.append((schema.__name__, messages[0]["content"]))
            return super().complete_json(model, messages, schema, deadline, **kwargs)

    fake = CaptureFakeLLM()
    core = CompanionCore(config, store, fake)
    core.bind_output("s-lang", "u-lang", RecordingOutputPort(core.on_playback_event))
    try:
        t_zh = core.on_input("s-lang", "1", "这件事反复困扰我，怎么办", TurnSignals())
        for ev in core.respond("s-lang", t_zh):
            core.dispatch(ev)
        assert core.wait_idle()
        assert "本轮控制：" in prompts[-1]
        zh_sys = next(p for name, p in agent_prompts if name == "SituationAssessment")
        assert "只输出严格符合 schema" in zh_sys

        agent_prompts.clear()
        core.bind_output("s-lang-en", "u-lang-en", RecordingOutputPort(core.on_playback_event))
        t_en = core.on_input(
            "s-lang-en", "1", "I am worried about tomorrow's test, what should I do?", TurnSignals()
        )
        for ev in core.respond("s-lang-en", t_en):
            core.dispatch(ev)
        assert core.wait_idle()
        assert "Turn control:" in prompts[-1]
        en_sys = next(p for name, p in agent_prompts if name == "SituationAssessment")
        assert "Return only a valid JSON object" in en_sys
    finally:
        core.close()


def test_http_trace_exposes_enriched_subtext_trajectory_and_deliberation_fields(
    config, store, tmp_path
):
    registry = tmp_path / "device-access.json"
    cred = tmp_path / "d1.json"
    provision(registry, cred, "dev-1", "u-trace")
    headers = client_headers(cred)

    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s-trace", "u-trace", RecordingOutputPort(core.on_playback_event))
    server = create_api_server(core, registry, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        t1 = core.on_input(
            "s-trace",
            "1",
            "I feel guilty for resting, what should I do?",
            TurnSignals(),
        )
        for ev in core.respond("s-trace", t1):
            core.dispatch(ev)
        assert core.wait_idle()

        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", timeout=5) as client:
            resp = client.get("/api/v1/sessions/s-trace/trace", headers=headers)
        assert resp.status_code == 200
        turn = resp.json()["turns"][0]
        assert "rest_guilt" in turn["subtext_cues"]
        assert turn["affect_trajectory"] == "initial"
        delib = turn["deliberation"]
        assert delib["analyst_assessment"] is not None
        assert delib["user_advocate"] is not None
        assert delib["micro_brief"] is not None
    finally:
        server.shutdown()
        server.server_close()
        core.close()


def test_r1_bilingual_zh_responses_and_fallbacks_under_default_english_config(config, store):
    assert config.settings.runtime.language == "en"
    assert config.stages["explore"]["fallback"] == "I'm right here—take your time."

    # Talker fallback and offer static fallback use Chinese baselines when user speaks Chinese
    core = CompanionCore(config, store, FakeLLM(streams=[RuntimeError("boom")]))
    port = RecordingOutputPort(core.on_playback_event)
    core.bind_output("s-r1-zh-1", "u-r1-zh-1", port)
    try:
        t1 = core.on_input("s-r1-zh-1", "1", "最近好烦，不知道怎么办", TurnSignals())
        outs = list(core.respond("s-r1-zh-1", t1))
        assert outs and outs[0].purpose == "action_offer"
        assert outs[0].text == config.zh_stages["templates"]["action_offer"]
    finally:
        core.close()

    # Non-offer Talker fallback on exception also returns Chinese stage fallback
    core2 = CompanionCore(config, store, FakeLLM(streams=[RuntimeError("boom")]))
    core2.bind_output("s-r1-zh-2", "u-r1-zh-2", RecordingOutputPort(core2.on_playback_event))
    try:
        t2 = core2.on_input("s-r1-zh-2", "1", "今天心口闷闷的，想找人说说", TurnSignals())
        outs2 = list(core2.respond("s-r1-zh-2", t2))
        assert outs2 and outs2[0].purpose == "fallback"
        assert outs2[0].text == config.zh_stages["explore"]["fallback"]
    finally:
        core2.close()


def test_r1_playback_offer_failure_moves_permission_to_explore(config, store):
    from companion.core.models import OutputEvent, PlaybackEvent

    class QueuedOnlyPort:
        def __init__(self) -> None:
            self.events: list[OutputEvent] = []

        def submit(self, event: OutputEvent) -> None:
            self.events.append(event)

        def cancel_before(self, session_id: str, generation: int) -> None:
            pass

    core = CompanionCore(config, store, FakeLLM())
    port = QueuedOnlyPort()
    core.bind_output("s-r1-offer-fail", "u-r1-offer-fail", port)
    try:
        t1 = core.on_input("s-r1-offer-fail", "1", "What should I do?", TurnSignals())
        for ev in core.respond("s-r1-offer-fail", t1):
            core.dispatch(ev)
        rt = core.sessions["s-r1-offer-fail"]
        assert rt.state.stage == Stage.permission and rt.state.pending_offer is not None
        assert not rt.state.pending_offer.active
        offer_event = port.events[-1]
        core.on_playback_event(
            PlaybackEvent(
                output_id=offer_event.output_id,
                session_id="s-r1-offer-fail",
                generation=offer_event.generation,
                status="failed",
                error="tts_timeout",
            )
        )
        assert rt.state.pending_offer is None
        assert rt.state.stage == Stage.explore
    finally:
        core.close()


def test_r1_direct_template_directives_respect_question_budget_zero(config, store):
    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s-r1-q0", "u-r1-q0", RecordingOutputPort(core.on_playback_event))
    try:
        core.set_preferences("u-r1-q0", max_questions_per_turn=0)
        t1 = core.on_input("s-r1-q0", "1", "我现在怎么办", TurnSignals())
        ctx = core.sessions["s-r1-q0"].contexts[t1]
        # Force waiting_card direct template directive
        core.sessions["s-r1-q0"].contexts[t1] = ctx.model_copy(update={"directive": "waiting_card"})
        outs = list(core.respond("s-r1-q0", t1))
        assert outs and outs[0].purpose == "waiting_card"
        assert "?" not in outs[0].text and "？" not in outs[0].text
    finally:
        core.close()


def test_r1_lock_order_no_nested_port_cancel_and_submit_metric_unlocked(config, store, tmp_path):
    import asyncio
    import sqlite3
    from types import SimpleNamespace

    from companion.adapters.xiaozhi.output import XiaozhiOutputPort
    from companion.core.models import OutputEvent

    core = CompanionCore(config, store, FakeLLM())
    observed_locks: list[bool] = []

    class LockCheckPort(RecordingOutputPort):
        def cancel_before(self, session_id, generation):
            rt = core.sessions[session_id]

            def probe() -> None:
                acquired = rt.lock.acquire(blocking=False)
                if acquired:
                    rt.lock.release()
                observed_locks.append(acquired)

            probe_thread = threading.Thread(target=probe)
            probe_thread.start()
            probe_thread.join(timeout=2)
            super().cancel_before(session_id, generation)

    core.bind_output("s-r1-lock", "u-r1-lock", LockCheckPort(core.on_playback_event))
    try:
        orig_add = store.add_input

        def fail_add(*args, **kwargs):
            raise sqlite3.OperationalError("injected db error")

        store.add_input = fail_add
        with pytest.raises(sqlite3.OperationalError):
            core.on_input("s-r1-lock", "1", "hello", TurnSignals())
        assert observed_locks == [True]
    finally:
        store.add_input = orig_add
        core.close()

    # XiaozhiOutputPort.submit must invoke metric outside self.lock (verify via cross-thread RLock probe)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    metric_lock_free: list[bool] = []

    async def _run_submit_check() -> None:
        class DummyTransport:
            async def encode(self, data):
                return []

            async def play(self, packets, text):
                pass

            async def send_emotion(self, event):
                pass

            async def stop(self):
                pass

            async def finish(self):
                pass

        port = XiaozhiOutputPort(
            loop,
            lambda ev: None,
            SimpleNamespace(cache_key=lambda t: t),
            DummyTransport(),
            tmp_path,
        )

        def check_metric(ev, name):
            def probe() -> None:
                acq = port.lock.acquire(blocking=False)
                if acq:
                    port.lock.release()
                metric_lock_free.append(acq)

            probe_thread = threading.Thread(target=probe)
            probe_thread.start()
            probe_thread.join(timeout=2)

        port.metric = check_metric
        try:
            port.submit(
                OutputEvent(output_id="o1", session_id="s1", turn_id=1, generation=1, text="hi")
            )
        finally:
            await port.close()

    try:
        loop.run_until_complete(_run_submit_check())
        assert metric_lock_free == [True]
    finally:
        asyncio.set_event_loop(None)
        loop.close()


def test_r1_publisher_card_constraints_and_followup_dedup(config):
    from datetime import date

    from companion.cognition.base import EvidenceRef, utcnow
    from companion.cognition.models import (
        CandidateAction,
        FollowupCandidate,
        SituationAssessment,
        SupportPlan,
    )
    from companion.cognition.publisher import validate_end_followups, validate_plan_actions
    from companion.core.emotion import EmotionRecord

    plan = SupportPlan(
        plan_id="p1",
        version=1,
        candidate_version=1,
        user_key="u",
        session_id="s",
        topic_revision=0,
        source_turn_id=1,
        source_user_index=1,
        checked_through_user_index=1,
        policy_revision=0,
        base_plan_version=0,
        boundary_revision=0,
        valid_until=utcnow(),
        review_status="approved",
        objective="invite_action",
        understanding="user stress",
        evidence=(EvidenceRef(kind="user_turn", id="1", claim="stress"),),
        candidate_actions=(
            CandidateAction(
                kind="card",
                action_id="concrete_step",
                when_met=True,
                exclusions_present=False,
                evidence=(EvidenceRef(kind="user_turn", id="1", claim="stress"),),
            ),
        ),
    )
    state = SessionState(session_id="s", user_key="u")

    # unsafe_relationship excludes concrete_step
    _, _, _, rej_unsafe = validate_plan_actions(
        plan,
        SituationAssessment(
            expressed_need="solve",
            pressure_types=("academic",),
            readiness="medium",
            support_constraints=("unsafe_relationship",),
        ),
        state,
        config,
        {1},
    )
    assert "V3" in {r.rule for r in rej_unsafe}

    # exhaustion without expressed_need=="solve" excludes card
    _, _, _, rej_exh = validate_plan_actions(
        plan,
        SituationAssessment(
            expressed_need="unknown",
            pressure_types=("academic",),
            readiness="medium",
            emotion_records=(
                EmotionRecord(
                    emotion="exhaustion",
                    subject="self",
                    polarity="affirmed",
                    time="current",
                    basis="self_report",
                ),
            ),
        ),
        state,
        config,
        {1},
    )
    assert "V4" in {r.rule for r in rej_exh}

    # Blank and duplicate followups are rejected/deduplicated before capping at 2
    today_s = date.today().isoformat()
    valid, rej_f = validate_end_followups(
        (
            FollowupCandidate(
                content="   ",
                due_date=today_s,
                importance=9,
                evidence=(EvidenceRef(kind="user_turn", id="1", claim="blank"),),
            ),
            FollowupCandidate(
                content="math quiz",
                due_date=today_s,
                importance=8,
                evidence=(EvidenceRef(kind="user_turn", id="1", claim="quiz"),),
            ),
            FollowupCandidate(
                content="math quiz",
                due_date=today_s,
                importance=5,
                evidence=(EvidenceRef(kind="user_turn", id="1", claim="dup"),),
            ),
            FollowupCandidate(
                content="sleep check",
                due_date=today_s,
                importance=7,
                evidence=(EvidenceRef(kind="user_turn", id="1", claim="sleep"),),
            ),
        ),
        {1},
        date.today(),
    )
    assert [f.content for f in valid] == ["math quiz", "sleep check"]
    assert len([r for r in rej_f if r.rule == "V7"]) == 2


def test_r1_http_api_crisis_outputs_runtime_error_and_trace_close_race(config, store, tmp_path):
    registry = tmp_path / "device-access.json"
    cred = tmp_path / "d1.json"
    provision(registry, cred, "dev-1", "u-http-r1")
    headers = client_headers(cred)

    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s-http-r1", "u-http-r1", RecordingOutputPort(core.on_playback_event))
    server = create_api_server(core, registry, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", timeout=5) as client:
            resp = client.post(
                "/api/v1/sessions/s-http-r1/turns",
                headers=headers,
                json={"text": "我不想活了"},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["outputs"] and data["outputs"][0]["type"] == "crisis_plan"

            # RuntimeError (e.g. persistence_failed) maps to 503 JSON, not 500 HTML
            core.sessions["s-http-r1"].persistence_failed = True
            err_resp = client.post(
                "/api/v1/sessions/s-http-r1/turns",
                headers=headers,
                json={"text": "hello"},
            )
            assert err_resp.status_code == 503
            assert err_resp.json()["error"] == "CONFLICT"

        # Trace falls back to DB end metadata even if rt still exists with lifecycle=="closed"
        core.bind_output("s-trace-closed", "u-http-r1", RecordingOutputPort(core.on_playback_event))
        core.on_input("s-trace-closed", "1", "有点累", TurnSignals())
        core.on_session_end("s-trace-closed", "user_exit")
        assert core.wait_idle()
        # Simulate in-memory rt still present with lifecycle=="closed"
        closed_rt = core.sessions.get("s-trace-closed")
        if closed_rt is None:
            from companion.core.runtime import SessionRuntime

            row = store.query("SELECT state FROM sessions WHERE session_id='s-trace-closed'")[0]
            st = SessionState.model_validate_json(row["state"])
            st.lifecycle = "closed"
            core.sessions["s-trace-closed"] = SessionRuntime(
                st, Snapshot(session_id="s-trace-closed", user_key="u-http-r1"), None
            )
        trace = core.export_session_trace("s-trace-closed", "u-http-r1")
        assert trace is not None and trace["session"]["end_reason"] == "user_exit"
    finally:
        server.shutdown()
        server.server_close()
        core.close()


def test_r1_workflows_effective_boundaries_and_migrate_closes_backup(tmp_path):
    import sqlite3
    from pathlib import Path

    from companion.cognition.base import EvidenceRef
    from companion.cognition.models import PlanCandidate
    from companion.cognition.workflows import _candidate_local_issues
    from companion.memory.models import MemoryBundle, MemoryItem
    from companion.store import Store

    revoked_bundle = MemoryBundle(
        boundaries=(
            MemoryItem(
                memory_id="m1",
                user_key="u",
                kind="interaction_boundary",
                key="b1",
                value="别问",
                scope="session",
                boundary_rule="no_topic_probe",
                target="current_topic",
                source_refs=(EvidenceRef(kind="user_turn", id="1", claim="stop"),),
                source_cursor=1,
            ),
            MemoryItem(
                memory_id="m2",
                user_key="u",
                kind="interaction_boundary",
                key="b1_allow",
                value="现在可以问",
                scope="session",
                boundary_rule="allow",
                target="current_topic",
                source_refs=(EvidenceRef(kind="user_turn", id="2", claim="allow"),),
                source_cursor=2,
            ),
        )
    )
    cand = PlanCandidate(
        objective="clarify",
        understanding="check in",
        evidence=(EvidenceRef(kind="user_turn", id="2", claim="allow"),),
        open_question="想从哪一块开始？",
    )
    assert not _candidate_local_issues(cand, revoked_bundle, "现在可以问")

    # Verify migrate() closes the v1 backup SQLite connection so unlink succeeds immediately
    db_path = tmp_path / "v1.db"
    schema = Path(__file__).parents[1] / "companion/store/schema.sql"
    db = sqlite3.connect(db_path)
    db.executescript(schema.read_text(encoding="utf-8"))
    db.commit()
    db.close()

    store_migrated = Store(db_path)
    try:
        backup = store_migrated.migration_backup
        assert backup is not None and backup.is_file()
        backup.unlink()
        assert not backup.exists()
    finally:
        store_migrated.close()


def test_r3_chinese_crisis_uses_zh_template_under_default_english_config(config, store):
    core = CompanionCore(config, store, FakeLLM())
    port = RecordingOutputPort(core.on_playback_event)
    core.bind_output("s-r3-zh-crisis", "u-r3-zh-crisis", port)
    try:
        assert config.settings.runtime.language == "en"
        core.on_input("s-r3-zh-crisis", "1", "我想自杀", TurnSignals())
        crisis_events = [ev for ev in port.events if ev.type == "crisis_plan"]
        assert crisis_events
        assert crisis_events[0].text == config.zh_crisis["opening"]
        assert any("\u4e00" <= ch <= "\u9fff" for ch in crisis_events[0].text)
    finally:
        core.close()


def test_r3_offer_expired_forces_zero_questions_and_ellipsis_fragment_guard(config, store):
    from companion.core.talker import Talker, compute_question_budget

    ctx_expired = TurnContext(
        session_id="s-r3-exp",
        turn_id=2,
        generation=1,
        text="Not right now",
        kind="user",
        stage=Stage.explore,
        mode="normal",
        snapshot=Snapshot(session_id="s-r3-exp", user_key="u-r3-exp"),
        signals=TurnSignals(),
        directive="offer_expired",
        t0=0.0,
    )
    assert compute_question_budget(ctx_expired, None, None) == 0

    talker = Talker(
        config,
        FakeLLM(streams=["That’s… I hear how wiped out you feel tonight. Let's pause here."]),
    )
    outs = [text for text, _ in talker.run(ctx_expired, [], threading.Event(), {}, [])]
    assert outs and outs[0] == "That’s… I hear how wiped out you feel tonight."

    core = CompanionCore(
        config,
        store,
        FakeLLM(streams=["No rush at all—want to stay here?", "Take your time."]),
    )
    core.bind_output("s-r3-exp", "u-r3-exp", RecordingOutputPort(core.on_playback_event))
    try:
        t1 = core.on_input(
            "s-r3-exp", "1", "Not that I don't want to, I'm just tired", TurnSignals()
        )
        rt = core.sessions["s-r3-exp"]
        rt.contexts[t1] = rt.contexts[t1].model_copy(update={"directive": "offer_expired"})
        ev = list(core.respond("s-r3-exp", t1))
        assert ev and ev[0].purpose == "offer_expired"
        assert "?" not in ev[0].text and "？" not in ev[0].text
    finally:
        core.close()
