"""Native v2 validation and transactional publication of plans, memories, and end tasks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from companion.content.catalog import card_eligibility_issues, exercise_eligibility_issues
from companion.core.config import Config
from companion.core.models import (
    Assessment,
    Followup,
    SeekerState,
    SessionState,
    Snapshot,
    Stage,
    StageProposal,
    TypedConfidence,
)
from companion.memory.models import MemoryCandidate

from .base import utcnow
from .budget import Budget
from .models import CognitiveJob, FollowupCandidate, SituationAssessment, SupportPlan
from .policy import plan_invalid_reason

if TYPE_CHECKING:
    from companion.core.api import CompanionCore
    from companion.memory.service import MemoryService
    from companion.store import Store

_V4_REASONS = frozenset(
    {
        "refused_this_session",
        "prior_negative_feedback",
        "session_limit",
        "emotion_excluded",
        "readiness_excluded",
        "current_need_has_no_action",
    }
)


@dataclass(frozen=True)
class ActionRejection:
    rule: str
    detail: str


def validate_plan_actions(
    plan: SupportPlan,
    analysis: SituationAssessment,
    state: SessionState,
    config: Config,
    allowed_turn_ids: set[int],
) -> tuple[tuple[str, ...], str | None, tuple[str, ...], list[ActionRejection]]:
    """Validate SupportPlan candidate actions directly against v2 session, card, and exercise rules."""
    rejected: list[ActionRejection] = []
    if state.mode == "crisis":
        if plan.candidate_actions:
            rejected.append(ActionRejection(rule="V8", detail="strategy_update"))
        return (), None, (), rejected

    allowed_cards: list[str] = []
    allowed_exercises: list[str] = []

    for action in plan.candidate_actions:
        source_turn_ids = tuple(int(r.id) for r in action.evidence if r.kind == "user_turn")
        if not source_turn_ids or not (set(source_turn_ids) <= allowed_turn_ids):
            rejected.append(ActionRejection(rule="V6", detail=action.action_id))
            continue
        if not action.when_met or action.exclusions_present:
            rejected.append(ActionRejection(rule="V3", detail=action.action_id))
            continue

        if action.kind == "card":
            resolved = config.resolve_card_id(action.action_id)
            card = config.cards.get(resolved)
            if not card:
                rejected.append(ActionRejection(rule="V3", detail=action.action_id))
                continue
            reasons = card_eligibility_issues(
                card,
                analysis,
                state,
                config,
                raw_action_id=action.action_id,
                enforce_need=False,
            )
            if analysis.expressed_need in ("listen", "quiet"):
                reasons.append("current_need_has_no_action")
            if reasons:
                if any(r not in _V4_REASONS for r in reasons):
                    rejected.append(ActionRejection(rule="V3", detail=action.action_id))
                if any(r in _V4_REASONS for r in reasons):
                    rejected.append(ActionRejection(rule="V4", detail=action.action_id))
                continue
            if card.id not in allowed_cards:
                allowed_cards.append(card.id)
        elif action.kind == "exercise":
            exercise = config.exercises.get(action.action_id)
            if not exercise:
                rejected.append(ActionRejection(rule="V3", detail=action.action_id))
                continue
            reasons = exercise_eligibility_issues(exercise, analysis, state, config)
            if reasons:
                if any(r not in _V4_REASONS for r in reasons):
                    rejected.append(ActionRejection(rule="V3", detail=exercise.id))
                if any(r in _V4_REASONS for r in reasons):
                    rejected.append(ActionRejection(rule="V4", detail=exercise.id))
                continue
            if exercise.id not in allowed_exercises:
                allowed_exercises.append(exercise.id)

    preferred_card = allowed_cards[0] if allowed_cards else None
    return tuple(allowed_cards), preferred_card, tuple(allowed_exercises), rejected


def validate_end_followups(
    followups: tuple[FollowupCandidate, ...],
    allowed_turn_ids: set[int],
    today: date,
) -> tuple[tuple[Followup, ...], list[ActionRejection]]:
    """Validate and cap FollowupCandidate proposals directly into Followup records."""
    rejected: list[ActionRejection] = []
    valid: list[Followup] = []
    for item in followups:
        content = item.content.strip()
        if not content:
            rejected.append(ActionRejection(rule="V7", detail=item.content))
            continue
        source_turn_ids = tuple(int(r.id) for r in item.evidence if r.kind == "user_turn")
        if not source_turn_ids or not (set(source_turn_ids) <= allowed_turn_ids):
            rejected.append(ActionRejection(rule="V6", detail="FollowupCandidate"))
            continue
        try:
            if date.fromisoformat(item.due_date) < today:
                raise ValueError("past due date")
        except ValueError:
            rejected.append(ActionRejection(rule="V7", detail=item.content))
            continue
        valid.append(
            Followup(
                content=content,
                due_date=item.due_date,
                importance=item.importance,
                source_turn_ids=source_turn_ids,
            )
        )
    valid.sort(key=lambda item: -item.importance)
    unique: list[Followup] = []
    seen: set[tuple[str, str]] = set()
    for item in valid:
        key = (item.content, item.due_date)
        if key in seen:
            rejected.append(ActionRejection(rule="V7", detail=item.content))
            continue
        seen.add(key)
        unique.append(item)
    for extra in unique[2:]:
        rejected.append(ActionRejection(rule="V7", detail=extra.content))
    return tuple(unique[:2]), rejected


def _assessment_from_analysis(analysis: SituationAssessment) -> Assessment:
    return Assessment(
        pressure_types=tuple(
            TypedConfidence(type=p, confidence=1) for p in analysis.pressure_types
        ),
        pathway_signals=analysis.pathway_signals,
        seeker_state=SeekerState(
            emotion_intensity=analysis.emotion_intensity,
            readiness=analysis.readiness,
        ),
        user_pref="solve"
        if analysis.expressed_need == "solve"
        else "listen"
        if analysis.expressed_need == "listen"
        else "unknown",
        user_state=analysis.topic_summary,
    )


def _snapshot_stage_proposal(
    analysis: SituationAssessment, plan: SupportPlan, source_turn_id: int
) -> tuple[StageProposal | None, bool]:
    if analysis.topic_change_proposal:
        return (
            StageProposal(
                to=Stage.explore, reason="topic_change", source_turn_ids=(source_turn_id,)
            ),
            True,
        )
    if plan.objective in ("invite_action", "invite_exercise") and plan.candidate_actions:
        return (
            StageProposal(
                to=Stage.permission,
                reason="ready_for_invitation",
                source_turn_ids=(source_turn_id,),
            ),
            False,
        )
    return None, False


def _commit_plan_and_snapshot(
    core: CompanionCore,
    store: Store,
    db,
    job: CognitiveJob,
    plan: SupportPlan,
    analysis: SituationAssessment,
    next_state: SessionState,
    current_snapshot: Snapshot,
    allowed_turn_ids: set[int],
) -> tuple[Snapshot | None, str]:
    allowed_cards, preferred_card, allowed_exercises, rejections = validate_plan_actions(
        plan, analysis, next_state, core.config, allowed_turn_ids
    )
    if rejections:
        return None, "card_or_exercise_validation"
    db.execute(
        "UPDATE support_plans SET status='superseded' WHERE session_id=? AND status='active'",
        (job.session_id,),
    )
    db.execute(
        "INSERT INTO support_plans VALUES (?,?,?,?,?,?,?)",
        (
            plan.plan_id,
            plan.version,
            plan.user_key,
            plan.session_id,
            plan.status,
            plan.valid_until.isoformat(),
            plan.model_dump_json(),
        ),
    )
    next_state.active_support_plan_id = plan.plan_id
    next_state.support_plan_version = plan.version
    stage_proposal, topic_changed = _snapshot_stage_proposal(analysis, plan, job.source_turn_id)
    snapshot = Snapshot(
        session_id=job.session_id,
        user_key=job.user_key,
        version=current_snapshot.version + 1,
        source_turn_id=job.source_turn_id,
        trigger=",".join(job.triggers),
        assessment=_assessment_from_analysis(analysis),
        stage_proposal=stage_proposal,
        allowed_cards=allowed_cards,
        preferred_card=preferred_card,
        offer_exercise=bool(allowed_exercises),
        preferred_exercise=allowed_exercises[0] if allowed_exercises else None,
        topic_changed=topic_changed,
        support_plan_id=plan.plan_id,
        support_plan_version=plan.version,
    )
    db.execute(
        "INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)",
        (
            snapshot.session_id,
            snapshot.version,
            snapshot.user_key,
            snapshot.source_turn_id,
            snapshot.model_dump_json(),
            snapshot.trigger,
            utcnow().isoformat(),
        ),
    )
    return snapshot, "accepted"


def _commit_end_summary(
    core: CompanionCore,
    store: Store,
    db,
    job: CognitiveJob,
    summary: str,
    followups: tuple[FollowupCandidate, ...],
    allowed_turn_ids: set[int],
    next_state: SessionState,
) -> str:
    end = db.execute(
        "SELECT final_turn_id,status FROM end_tasks WHERE session_id=?",
        (job.session_id,),
    ).fetchone()
    if end and end[0] == job.source_turn_id and end[1] == "pending":
        valid_followups, _ = validate_end_followups(
            followups, allowed_turn_ids, date.fromisoformat(core.today())
        )
        store.write_followups(db, job.user_key, valid_followups)
        db.execute(
            "UPDATE sessions SET summary=?,lifecycle='closed' WHERE session_id=?",
            (summary, job.session_id),
        )
        db.execute(
            "UPDATE end_tasks SET status='done',last_error=NULL,attempt_count=attempt_count+1,updated_at=? WHERE session_id=?",
            (utcnow().isoformat(), job.session_id),
        )
        next_state.lifecycle = "closed"
        return "accepted"
    return "not_produced"


def _resolve_job_status(
    job: CognitiveJob,
    plan_committed: bool,
    plan_reason: str,
    summary_result: str,
    memory_results: tuple[str, ...],
    consolidation_review: dict[str, Any] | None,
    failure_status: str | None,
) -> str:
    accepted_memory = any(r.startswith(("accepted:", "duplicate:")) for r in memory_results)
    rejected_memory = any(r.startswith("rejected:") for r in memory_results)
    rejected_claims = consolidation_review and consolidation_review["status"] in (
        "filtered",
        "unavailable",
    )
    goal = (
        plan_committed
        if job.kind in ("routine", "deliberation")
        else summary_result == "accepted"
        if job.kind == "end_consolidation"
        else accepted_memory
    )
    if goal and not rejected_memory and not rejected_claims:
        return "completed"
    if goal or accepted_memory:
        return "partial"
    if plan_reason == "final_cas_conflict":
        return failure_status or "superseded"
    return failure_status or "rejected"


def publish_job_result(
    core: CompanionCore,
    store: Store,
    memory: MemoryService,
    job: CognitiveJob,
    source_state: SessionState,
    plan: SupportPlan | None,
    analysis: SituationAssessment | None,
    candidates: tuple[MemoryCandidate, ...],
    summary: str | None,
    allowed: set[tuple[str, str]],
    plan_reason: str,
    budget: Budget,
    *,
    failure_status: str | None = None,
    followups: tuple[FollowupCandidate, ...] = (),
    consolidation_review: dict[str, Any] | None = None,
) -> None:
    """Commit validated SupportPlan, Snapshot, memories, and end_tasks under quadruple-version CAS."""
    rt = core.sessions.get(job.session_id)
    if rt is None:
        store.finish_job(job.job_id, "cancelled", error="session_removed")
        return
    with core.user_lock(job.user_key), rt.lock:
        with store.transaction() as db:
            state = rt.state
            if (
                job.user_key in core.purging
                or job.epoch != core.user_epochs.get(job.user_key, 0)
                or budget.cancel.is_set()
            ):
                store.finish_job(job.job_id, "cancelled", error="purge_or_cancel", db=db)
                return

            if plan:
                plan_reason = (
                    plan_invalid_reason(
                        plan,
                        state,
                        store.revisions(job.user_key, db),
                        store.memory_items(job.user_key, db),
                    )
                    or "accepted"
                )
                if (
                    state.support_plan_version != job.base_plan_version
                    or state.user_turns != plan.checked_through_user_index
                ):
                    plan_reason = "final_cas_conflict"
                if plan_reason != "accepted":
                    plan = None

            # Commit memories independently; newer sources/versions are checked per item.
            memory_results = memory.commit(
                candidates, source_state, job.source_turn_id, allowed, db
            )

            if plan:
                invalid_after_memory = plan_invalid_reason(
                    plan,
                    state,
                    store.revisions(job.user_key, db),
                    store.memory_items(job.user_key, db),
                ) or (
                    "boundary_changed_in_publication"
                    if store.revisions(job.user_key, db)["boundary_revision"]
                    != plan.boundary_revision
                    else None
                )
                if invalid_after_memory:
                    plan, plan_reason = None, invalid_after_memory

            next_state = state.model_copy(deep=True)
            snapshot = None
            allowed_turn_ids = {int(i) for k, i in allowed if k == "user_turn"}
            if plan and analysis is not None:
                snapshot, plan_reason = _commit_plan_and_snapshot(
                    core, store, db, job, plan, analysis, next_state, rt.snapshot, allowed_turn_ids
                )
                if snapshot is None:
                    plan = None

            summary_result = (
                _commit_end_summary(
                    core, store, db, job, summary, followups, allowed_turn_ids, next_state
                )
                if job.kind == "end_consolidation" and summary is not None
                else "not_produced"
            )
            status = _resolve_job_status(
                job,
                bool(plan),
                plan_reason,
                summary_result,
                memory_results,
                consolidation_review,
                failure_status,
            )
            store.save_state(next_state)
            store.finish_job(
                job.job_id,
                status,
                result={
                    "plan": plan_reason,
                    "memory": memory_results,
                    "summary": summary_result,
                    "consolidation_review": consolidation_review,
                    "budget": budget.report(),
                },
                db=db,
            )
        rt.state = next_state
        if snapshot:
            rt.snapshot = snapshot
    if next_state.lifecycle == "closed":
        with core.registry_lock:
            core.sessions.pop(job.session_id, None)
