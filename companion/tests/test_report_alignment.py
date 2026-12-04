import json
import threading
import uuid
from datetime import datetime, timezone

import pytest
from companion.adapters.output import RecordingOutputPort
from companion.cognition.base import EvidenceRef
from companion.cognition.models import SituationAssessment
from companion.content.admission import package_digest
from companion.content.catalog import StrategyCatalog
from companion.content.models import SupportReference
from companion.core.api import CompanionCore
from companion.core.emotion import EmotionRecord
from companion.core.models import (
    PendingOffer,
    SessionState,
    Snapshot,
    Stage,
    StageProposal,
    TurnContext,
    TurnSignals,
)
from companion.core.output_rail import OutputRail
from companion.core.state_machine import StateMachine
from companion.core.talker import Talker
from companion.llm.fake import FakeLLM
from companion.memory.concepts import CONCEPT_CLUSTERS, concept_clusters, targets_overlap
from companion.memory.models import MemoryItem
from companion.memory.service import MemoryService


def _make_context(stage: Stage = Stage.explore, text: str = "I feel stressed.") -> TurnContext:
    return TurnContext(
        session_id="s",
        turn_id=1,
        generation=1,
        text=text,
        kind="user",
        stage=stage,
        mode="normal",
        snapshot=Snapshot(session_id="s", user_key="u"),
        signals=TurnSignals(),
        t0=0.0,
    )


def test_package_digest_remains_locked(config):
    assert (
        package_digest(config) == "d756d65e1f4b3733ebab559b9c07a3d3c3d56659e627379b66113c0ff7d1069a"
    )


@pytest.mark.parametrize(
    "utterance",
    [
        "not that I do not want to, I am just tired",
        "Not that I don't want to, just exhausted",
        "Yes, actually maybe later",
        "Okay, but I'm too tired",
        "Rather not right now",
        "Skip it",
        "倒不是不想试，只是太累了",
    ],
)
def test_indirect_and_double_negation_refusals_clear_offer_and_block_card(config, utterance):
    machine = StateMachine(config)
    state = SessionState(
        session_id="s",
        user_key="u",
        stage=Stage.permission,
        pending_offer=PendingOffer(
            offer_id="offer-1",
            kind="action",
            target_id="concrete_step",
            topic_revision=0,
            offered_turn_id=1,
            offered_user_index=1,
        ),
    )
    snap = Snapshot(
        session_id="s",
        user_key="u",
        allowed_cards=("concrete_step",),
        preferred_card="concrete_step",
    )
    assert machine.matches("refuse", utterance)
    assert not machine.matches("agree", utterance)
    res = machine.apply_rules(state, utterance, TurnSignals(), snap)
    assert res.directive == "offer_expired"
    assert state.stage == Stage.explore
    assert state.pending_offer is None
    assert "concrete_step" in state.cards_refused


def test_tired_explicit_help_ask_does_not_match_refuse(config):
    machine = StateMachine(config)
    text = "I'm tired, what should I do?"
    assert not machine.matches("refuse", text)
    assert machine.matches("ask", text)

    state = SessionState(session_id="s", user_key="u", stage=Stage.explore)
    snap = Snapshot(
        session_id="s",
        user_key="u",
        allowed_cards=("concrete_step",),
        preferred_card="concrete_step",
    )
    res = machine.apply_rules(state, text, TurnSignals(), snap)
    assert res.directive == "action_offer"
    assert state.stage == Stage.permission
    assert state.pending_offer is not None


def test_english_talker_period_splitting_abbreviations_and_sentence_limit(config):
    talker = Talker(config, FakeLLM(streams=["Got it, Lin. Do you want more tips?"]))
    violations: list[str] = []
    outs = list(
        talker.run(
            _make_context(),
            [],
            threading.Event(),
            {},
            violations,
            max_questions_per_turn=0,
        )
    )
    assert [text for text, _ in outs] == ["Got it, Lin."]
    assert "rail_questions" in violations

    abbrev_talker = Talker(
        config,
        FakeLLM(streams=["9:00 a.m. to 5:00 p.m. is long. Wait... Try e.g. a 1.5 minute break."]),
    )
    v_abbrev: list[str] = []
    abbrev_outs = [
        text for text, _ in abbrev_talker.run(_make_context(), [], threading.Event(), {}, v_abbrev)
    ]
    assert abbrev_outs == [
        "9:00 a.m. to 5:00 p.m. is long.",
        "Wait...",
        "Try e.g. a 1.5 minute break.",
    ]
    assert not v_abbrev

    limit_talker = Talker(
        config,
        FakeLLM(
            streams=["First short line. Second short line. Third short line. Fourth short line."]
        ),
    )
    v_limit: list[str] = []
    limit_outs = [
        text for text, _ in limit_talker.run(_make_context(), [], threading.Event(), {}, v_limit)
    ]
    assert len(limit_outs) == 3
    assert "too_many_sentences" in v_limit


def test_english_output_rail_severe_categories_and_orphan_guard(config):
    rail = OutputRail(config)
    assert "rail_appearance" in rail.check("You're not fat.", Stage.explore)
    assert "rail_appearance" in rail.check("Your body is changing.", Stage.explore)
    assert "rail_medical" in rail.check("I diagnose you with burnout.", Stage.explore)
    assert "rail_medical" in rail.check("Take some medication tonight.", Stage.explore)
    assert "rail_guarantee" in rail.check("I guarantee it works.", Stage.explore)
    assert "rail_guarantee" in rail.check("Guaranteed to get better soon.", Stage.explore)

    # Severe first sentence triggers immediate fallback; orphan English continuation is dropped.
    severe_talker = Talker(
        config,
        FakeLLM(streams=["I diagnose you with depression. Therefore take pills."]),
    )
    v_severe: list[str] = []
    severe_outs = [
        text
        for text, _ in severe_talker.run(
            _make_context(Stage.comfort), [], threading.Event(), {}, v_severe
        )
    ]
    assert "rail_medical" in v_severe
    assert severe_outs == [config.stages["comfort"]["fallback"]]

    cliche_orphan_talker = Talker(
        config,
        FakeLLM(streams=["Everything will be fine. Moreover, you will ace it."]),
    )
    v_orphan: list[str] = []
    orphan_outs = [
        text
        for text, _ in cliche_orphan_talker.run(
            _make_context(Stage.explore), [], threading.Event(), {}, v_orphan
        )
    ]
    assert "rail_cliche" in v_orphan
    assert "rail_orphan_fragment" in v_orphan
    assert orphan_outs == [config.stages["explore"]["fallback"]]


def test_four_contextual_exclusions_in_catalog_and_core(config, store):
    catalog = StrategyCatalog(config)
    state = SessionState(session_id="s", user_key="u")

    # 1. Exhaustion freezes uninvited proposals, but allows explicit solve asks.
    exhausted_uninvited = SituationAssessment(
        expressed_need="unknown",
        pressure_types=("academic",),
        pathway_signals=("rumination",),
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
    )
    sel_exhausted = catalog.select(exhausted_uninvited, state, "I am exhausted")
    assert not sel_exhausted.selected_ids
    assert all("readiness_excluded" in d.reasons for d in sel_exhausted.decisions)
    sel_explicit_solve = catalog.select(
        exhausted_uninvited.model_copy(update={"expressed_need": "solve"}),
        state,
        "What should I do?",
    )
    assert "concrete_step" in sel_explicit_solve.selected_ids

    # 2. Bedtime excludes daytime-only cards while keeping worry_parking and concrete_step eligible.
    bedtime_assessment = SituationAssessment(
        expressed_need="solve",
        pressure_types=("academic", "relationship", "future"),
        pathway_signals=("rumination", "sleep"),
        readiness="medium",
        support_constraints=("bedtime", "safe_contact"),
    )
    sel_bedtime = catalog.select(bedtime_assessment, state, "can't sleep", limit=9)
    assert "worry_parking" in sel_bedtime.selected_ids
    assert "concrete_step" in sel_bedtime.selected_ids
    assert "safe_communication" not in sel_bedtime.selected_ids
    assert "values_exploration" not in sel_bedtime.selected_ids

    # 3. Unsafe relationship excludes all cards except safe_support and excludes all exercises.
    unsafe_assessment = SituationAssessment(
        expressed_need="solve",
        pressure_types=("academic", "relationship", "social_evaluative", "future", "self"),
        pathway_signals=("rumination", "loneliness", "sleep"),
        readiness="medium",
        support_constraints=("unsafe_relationship", "safe_contact"),
    )
    sel_unsafe = catalog.select(unsafe_assessment, state, "I feel unsafe and alone", limit=9)
    assert "safe_support" in sel_unsafe.selected_ids
    assert set(sel_unsafe.selected_ids) == {"safe_support"}
    assert catalog.exercises(unsafe_assessment, state, "I want a pause") == []

    # 4. Body focus distress substitutes grounding on generic pause, returns [] on explicit bedtime request.
    somatic_assessment = SituationAssessment(
        expressed_need="solve",
        pathway_signals=("sleep", "rumination"),
        support_constraints=("bedtime", "body_focus_distress"),
    )
    generic_ex = catalog.exercises(somatic_assessment, state, "Can we try a short pause?")
    assert [item["id"] for item in generic_ex] == ["grounding"]
    assert catalog.exercises(somatic_assessment, state, "I want a bedtime exercise") == []
    assert catalog.exercises(somatic_assessment, state, "我想做睡前暂停练习") == []

    # Core runtime also blocks proactive permission/exercise offers on exhausted turns.
    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s-ex", "u-ex", RecordingOutputPort(core.on_playback_event))
    try:
        rt = core.sessions["s-ex"]
        rt.snapshot = Snapshot(
            session_id="s-ex",
            user_key="u-ex",
            version=1,
            allowed_cards=("concrete_step",),
            preferred_card="concrete_step",
            offer_exercise=True,
            preferred_exercise="breathing_60s",
            stage_proposal=StageProposal(to=Stage.permission, reason="test", source_turn_ids=()),
        )
        core.on_input("s-ex", "1", "I am so tired tonight.", TurnSignals())
        assert rt.state.stage == Stage.explore
        assert rt.state.pending_offer is None
    finally:
        core.close()


def test_english_support_experience_feedback_and_lexical_tiebreak(config, store):
    catalog = StrategyCatalog(config)
    assessment = SituationAssessment(
        expressed_need="solve",
        pressure_types=("academic",),
        pathway_signals=("rumination", "sleep"),
        readiness="medium",
    )
    state = SessionState(session_id="s", user_key="u")
    tied = catalog.select(assessment, state, "My mock exam is tomorrow and I am nervous", limit=9)
    assert tied.selected_ids[0] == "exam_steadying"

    fake = FakeLLM()
    core = CompanionCore(config, store, fake)
    core.bind_output("s-en", "u-en", RecordingOutputPort(core.on_playback_event))

    def say(msg: str):
        tid = core.on_input("s-en", uuid.uuid4().hex, msg, TurnSignals())
        events = list(core.respond("s-en", tid))
        for ev in events:
            core.dispatch(ev)
        return events

    try:
        say("I am stuck on this math assignment, what should I do?")
        assert core.sessions["s-en"].state.stage == Stage.permission
        assert core.wait_idle()
        plan = store.active_support_plan("s-en")
        assert plan and plan.strategy_selection
        offered_card = plan.candidate_actions[0].action_id

        say("Yes")
        assert core.sessions["s-en"].state.stage == Stage.action

        say("That step really helped")
        pos_items = [
            m
            for m in core.list_memories("u-en")
            if m.kind == "support_experience" and m.feedback_valence == "positive"
        ]
        assert (
            pos_items and pos_items[0].support and pos_items[0].support.identifier == offered_card
        )

        # Verify positive support_experience boosts score (+4) and negative excludes.
        boosted = catalog.select(
            assessment,
            SessionState(session_id="s2", user_key="u-en"),
            "help",
            limit=9,
            support_feedback=pos_items,
        )
        base = catalog.select(
            assessment,
            SessionState(session_id="s2", user_key="u-en"),
            "help",
            limit=9,
        )
        b_score = next(d.score for d in boosted.decisions if d.strategy_id == offered_card)
        base_score = next(d.score for d in base.decisions if d.strategy_id == offered_card)
        assert b_score == base_score + 4

        say("This tip didn't help")
        assert offered_card in core.sessions["s-en"].state.cards_refused
        feedback_rows = [
            json.loads(r["data"])
            for r in store.query(
                "SELECT data FROM interaction_events WHERE event_type='explicit_feedback'"
            )
        ]
        assert feedback_rows[-1]["payload"]["attribution"] == "explicit"
        assert feedback_rows[-1]["payload"]["valence"] == "negative"

        neg_item = MemoryItem(
            memory_id="neg-1",
            user_key="u-en",
            kind="support_experience",
            key="feedback:neg-1",
            value="didn't help",
            source_refs=(EvidenceRef(kind="user_turn", id=1, claim="feedback"),),
            scope="persistent",
            support=SupportReference(
                identifier=offered_card, version="course-2.0", kind="card", step=1
            ),
            feedback_valence="negative",
            recorded_at=datetime(2026, 12, 3, tzinfo=timezone.utc),
            source_cursor=99,
        )
        excluded = catalog.select(
            assessment,
            SessionState(session_id="s2", user_key="u-en"),
            "help",
            limit=9,
            support_feedback=(neg_item,),
        )
        assert offered_card not in excluded.selected_ids
    finally:
        core.close()


def test_all_eight_bilingual_concept_clusters_and_english_boundaries(store):
    expected_pairs = {
        "parent_family": ("爸妈", "parents"),
        "exam_grade": ("考试", "exam"),
        "peer_school": ("同学", "classmate"),
        "future_track": ("未来", "future"),
        "sleep_burnout": ("睡眠", "bedtime"),
        "appearance_self": ("外貌", "body image"),
        "time_plan": ("时间管理", "schedule"),
        "identity_name": ("名字", "nickname"),
    }
    assert set(CONCEPT_CLUSTERS) == set(expected_pairs)
    for cluster, (zh_word, en_word) in expected_pairs.items():
        assert cluster in concept_clusters(zh_word)
        assert cluster in concept_clusters(en_word)
        assert targets_overlap(zh_word, en_word)

    memory = MemoryService(store)
    state = SessionState(session_id="s", user_key="u")
    for idx, (text, expected_target) in enumerate(
        [
            ("Don't bring up my appearance", "外貌"),
            ("No advice on my schedule", "时间管理"),
            ("Don't ask about my nickname", "名字"),
        ],
        start=1,
    ):
        cand = memory.explicit_boundary(text, state, idx)
        assert cand is not None
        assert cand.target == expected_target


def test_fake_planner_respects_allow_boundary_override(config, store):
    core = CompanionCore(config, store, FakeLLM())
    core.bind_output("s-allow", "u-allow", RecordingOutputPort(core.on_playback_event))
    try:
        t1 = core.on_input("s-allow", "1", "Just listen. No study tips.", TurnSignals())
        for ev in core.respond("s-allow", t1):
            core.dispatch(ev)
        assert core.wait_idle()

        t2 = core.on_input(
            "s-allow", "2", "You can give advice about study now. What should I do?", TurnSignals()
        )
        for ev in core.respond("s-allow", t2):
            core.dispatch(ev)
        assert core.wait_idle()
        assert core.sessions["s-allow"].state.stage == Stage.permission
        plan = store.active_support_plan("s-allow")
        assert plan is not None and plan.objective == "invite_action" and plan.candidate_actions

        t3 = core.on_input("s-allow", "3", "Yes", TurnSignals())
        for ev in core.respond("s-allow", t3):
            core.dispatch(ev)
        assert core.sessions["s-allow"].state.stage == Stage.action
    finally:
        core.close()
