import sqlite3
from datetime import date

import pytest
from companion.cognition.base import EvidenceRef, utcnow
from companion.cognition.models import (
    CandidateAction,
    FollowupCandidate,
    MemoryCandidate,
    SituationAssessment,
    SupportPlan,
)
from companion.cognition.publisher import validate_end_followups, validate_plan_actions
from companion.core.models import (
    Followup,
    SessionState,
    Snapshot,
    Stage,
    TurnSignals,
)
from companion.memory.service import MemoryService


def _plan(*actions: CandidateAction) -> SupportPlan:
    return SupportPlan(
        plan_id="plan-1",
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
        understanding="user shared stress",
        evidence=(EvidenceRef(kind="user_turn", id="1", claim="user shared stress"),),
        candidate_actions=tuple(actions),
    )


def test_publisher_rejects_unsourced_action_and_memory_service_rejects_unsourced_memory(
    config, store
):
    state = SessionState(session_id="s", user_key="u", stage=Stage.comfort)
    store.create_session(state)
    turn_id = store.add_input(state, "1", "hello", "user", TurnSignals())

    plan = _plan(
        CandidateAction(
            kind="card",
            action_id="concrete_step",
            when_met=True,
            exclusions_present=False,
            evidence=(EvidenceRef(kind="user_turn", id="999", claim="bad ref"),),
        )
    )
    allowed_cards, preferred, _, rejected = validate_plan_actions(
        plan, SituationAssessment(), state, config, {turn_id}
    )
    assert not allowed_cards
    assert preferred is None
    assert {r.rule for r in rejected} >= {"V6"}

    memory = MemoryService(store)
    unsourced = MemoryCandidate(
        kind="fact_preference",
        key="sleep_pref",
        value="prefers quiet nights",
        scope="persistent",
        epistemic_status="stated",
        source_refs=(EvidenceRef(kind="user_turn", id="999", claim="bad ref"),),
    )
    results = memory.commit([unsourced], state, turn_id, allowed={("user_turn", str(turn_id))})
    assert results and results[0].startswith("rejected:")


def test_empty_target_side_does_not_match_everything(config):
    # This rule is independent of concrete_step's expanded course target set.
    config.cards["concrete_step"].targets.pressure_types = []
    analysis = SituationAssessment(pressure_types=("academic",))
    plan = _plan(
        CandidateAction(
            kind="card",
            action_id="concrete_step",
            when_met=True,
            exclusions_present=False,
            evidence=(EvidenceRef(kind="user_turn", id="1", claim="stress"),),
        )
    )
    allowed_cards, _, _, rejected = validate_plan_actions(
        plan, analysis, SessionState(session_id="s", user_key="u"), config, {1}
    )
    assert not allowed_cards
    assert "V3" in {r.rule for r in rejected}


def test_crisis_rejects_strategy_but_keeps_sourced_memory(config, store):
    state = SessionState(session_id="s", user_key="u", mode="crisis", stage=Stage.explore)
    store.create_session(state)
    turn_id = store.add_input(state, "1", "call me Alex", "user", TurnSignals())

    plan = _plan(
        CandidateAction(
            kind="card",
            action_id="concrete_step",
            when_met=True,
            exclusions_present=False,
            evidence=(EvidenceRef(kind="user_turn", id=str(turn_id), claim="stress"),),
        )
    )
    allowed_cards, _, allowed_exercises, rejected = validate_plan_actions(
        plan, SituationAssessment(), state, config, {turn_id}
    )
    assert not allowed_cards
    assert not allowed_exercises
    assert "V8" in {r.rule for r in rejected}

    memory = MemoryService(store)
    sourced = MemoryCandidate(
        kind="fact_preference",
        key="nickname",
        value="Alex",
        scope="persistent",
        epistemic_status="stated",
        source_refs=(EvidenceRef(kind="user_turn", id=str(turn_id), claim="call me Alex"),),
    )
    results = memory.commit([sourced], state, turn_id, allowed={("user_turn", str(turn_id))})
    assert results and results[0].startswith("accepted:")


def test_invalid_dates_and_followup_count():
    candidates = [
        FollowupCandidate(
            content=str(i),
            due_date=date.today().isoformat(),
            importance=i + 1,
            evidence=(EvidenceRef(kind="user_turn", id="1", claim="followup"),),
        )
        for i in range(3)
    ]
    candidates.append(
        FollowupCandidate(
            content="bad",
            due_date="not-a-date",
            evidence=(EvidenceRef(kind="user_turn", id="1", claim="bad date"),),
        )
    )
    valid, rejected = validate_end_followups(tuple(candidates), {1}, date.today())
    assert [item.content for item in valid] == ["2", "1"]
    assert len([r for r in rejected if r.rule == "V7"]) == 2


def test_snapshot_and_memory_publish_is_atomic(store):
    state = SessionState(session_id="s", user_key="u")
    store.create_session(state)
    turn_id = store.add_input(state, "1", "name", "user", TurnSignals())
    snapshot = Snapshot(session_id="s", user_key="u", version=1)
    with store.transaction() as db:
        db.execute(
            "INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)",
            ("s", 1, "u", 0, snapshot.model_dump_json(), "test", "2026-11-04T00:00:00+00:00"),
        )
    followups = (
        Followup(
            content="must-rollback",
            due_date=date.today().isoformat(),
            source_turn_ids=(turn_id,),
        ),
    )
    with pytest.raises(sqlite3.IntegrityError), store.transaction() as db:
        store.write_followups(db, "u", followups)
        db.execute(
            "INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)",
            ("s", 1, "u", 0, snapshot.model_dump_json(), "test", "2026-11-04T00:00:00+00:00"),
        )
    assert not store.query("SELECT * FROM followups")
    assert len(store.query("SELECT * FROM snapshots")) == 1


def test_followup_reservation_asked_once_and_higher_importance_kept(store):
    state = SessionState(session_id="s", user_key="u")
    store.create_session(state)
    first = store.add_input(state, "1", "old", "user", TurnSignals())
    second = store.add_input(state, "2", "new", "user", TurnSignals())
    today = date.today().isoformat()
    valid_followups, rejected = validate_end_followups(
        (
            FollowupCandidate(
                content="exam",
                due_date=today,
                importance=8,
                evidence=(EvidenceRef(kind="user_turn", id=str(second), claim="exam"),),
            ),
            FollowupCandidate(
                content="homework",
                due_date=today,
                importance=6,
                evidence=(EvidenceRef(kind="user_turn", id=str(first), claim="homework"),),
            ),
        ),
        {first, second},
        date.today(),
    )
    assert not rejected
    with store.transaction() as db:
        store.write_followups(db, "u", valid_followups)
    reserved = store.reserve_followup("u", "s", today)
    assert reserved and reserved["content"] == "exam"
    store.mark_followup_asked(reserved["id"], "s")
    reserved2 = store.reserve_followup("u", "s", today)
    assert reserved2 and reserved2["content"] == "homework"
    assert not store.reserve_followup("u", "s", today)
