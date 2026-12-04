"""Finite routine/deliberation workflows, surgical patching, and delta checks."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import timedelta
from threading import Event
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from companion.content.catalog import StrategyCatalog
from companion.content.models import StrategySelection
from companion.core.config import Config
from companion.core.models import SessionState, Stage
from companion.memory.models import MemoryBundle, MemoryCandidate

from .agents import Agents
from .base import EvidenceRef
from .budget import Budget
from .consolidation import ConsolidationGrounder, bind_quotes, extractive_summary
from .models import (
    CognitiveJob,
    Consolidation,
    ConversationalMicroBrief,
    DeltaResult,
    PlanCandidate,
    ReviewBrief,
    ReviewResult,
    SituationAssessment,
    SupportPlan,
    SurgicalPatch,
)
from .policy import NON_ACTION, boundary_blocks_probe, effective_boundaries, plan_invalid_reason
from .scheduler import REPAIR_TRIGGERS

if TYPE_CHECKING:
    from companion.core.api import CompanionCore
    from companion.store import Store


@dataclass(frozen=True)
class CognitionDeps:
    core: CompanionCore
    store: Store
    config: Config
    agents: Agents
    grounder: ConsolidationGrounder
    catalog: StrategyCatalog
    brief_pool: ThreadPoolExecutor
    validate: Callable[[CognitiveJob, BaseModel, set[tuple[str, str]]], None]
    drain_brief: Callable[[Future | None, Event], None]


@dataclass(frozen=True)
class DeliberationOutcome:
    plan: SupportPlan | None
    plan_reason: str


def evidence_in(value: object):
    """Yield every EvidenceRef nested within a Pydantic contract or collection."""
    if isinstance(value, EvidenceRef):
        yield value
    elif isinstance(value, BaseModel):
        for name in type(value).model_fields:
            yield from evidence_in(getattr(value, name))
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from evidence_in(item)


def apply_surgical_patch(candidate: PlanCandidate, patch: SurgicalPatch) -> PlanCandidate:
    """Apply a Critic surgical patch onto a PlanCandidate without full replanning."""
    updates: dict[str, object] = {}
    if patch.objective is not None:
        updates["objective"] = patch.objective
    if patch.clear_open_question:
        updates["open_question"] = None
    elif patch.open_question is not None:
        updates["open_question"] = patch.open_question
    if patch.drop_candidate_actions:
        updates["candidate_actions"] = ()
    if patch.response_guidance is not None:
        updates["response_guidance"] = patch.response_guidance
    if patch.pacing_cue is not None:
        if candidate.micro_brief is not None:
            updates["micro_brief"] = candidate.micro_brief.model_copy(
                update={"pacing_cue": patch.pacing_cue}
            )
        else:
            updates["micro_brief"] = ConversationalMicroBrief(pacing_cue=patch.pacing_cue)
    return candidate.model_copy(update=updates) if updates else candidate


def _validate_candidate_actions(
    candidate: PlanCandidate,
    config: Config,
    selection: StrategySelection,
    exercise_ids: set[str],
) -> None:
    if any(
        (
            action.kind == "card"
            and config.resolve_card_id(action.action_id) not in selection.selected_ids
        )
        or (action.kind == "exercise" and action.action_id not in exercise_ids)
        for action in candidate.candidate_actions
    ):
        raise ValueError("Candidate action was excluded by strategy retrieval")
    if any(
        not action.when_met or action.exclusions_present for action in candidate.candidate_actions
    ):
        raise ValueError("Candidate action did not meet its prerequisites")


def _candidate_local_issues(
    candidate: PlanCandidate, bundle: MemoryBundle, user_text: str
) -> list[str]:
    issues: list[str] = []
    if candidate.open_question and (
        any(
            avoid.kind == "no_topic_probe" and avoid.target in (None, "current_topic")
            for avoid in candidate.avoid
        )
        or any(
            boundary_blocks_probe(b, candidate.open_question, user_text)
            for b in effective_boundaries(bundle)
        )
    ):
        issues.append(
            "open_question与当前no_topic_probe冲突；删除问题，或仅在用户没有该边界时删除无依据的avoid项。"
        )
    if (candidate.objective in NON_ACTION and candidate.candidate_actions) or (
        candidate.objective not in NON_ACTION
        and candidate.objective != "provide_information"
        and not candidate.candidate_actions
    ):
        issues.append("objective与candidate_actions状态不一致。")
    return issues


def run_consolidation_workflow(
    job: CognitiveJob,
    payload: dict[str, Any],
    allowed: set[tuple[str, str]],
    agents: Agents,
    grounder: ConsolidationGrounder,
    validate: Callable[[CognitiveJob, BaseModel, set[tuple[str, str]]], None],
    budget: Budget,
) -> tuple[tuple[MemoryCandidate, ...], tuple[Any, ...], str | None, dict[str, Any] | None]:
    """Run memory or end_consolidation extraction, grounding, and extractive summary."""
    if not any(k == "user_turn" for k, _ in allowed):
        summary = "" if job.kind == "end_consolidation" else None
        return (), (), summary, None
    result, _ = agents.call(
        job,
        "end" if job.kind == "end_consolidation" else "memory",
        Consolidation,
        payload,
        budget,
        validate=lambda value: validate(job, value, allowed),
    )
    validate(job, result, allowed)
    candidates, followups, consolidation_review = grounder.filter(
        job, result.memory_candidates, result.followups, payload, budget
    )
    summary = (
        extractive_summary(bind_quotes(result.summary_evidence, payload["history"]))
        if job.kind == "end_consolidation"
        else None
    )
    return candidates, followups, summary, consolidation_review


def check_delta_compatibility(
    core: CompanionCore,
    store: Store,
    agents: Agents,
    validate: Callable[[CognitiveJob, BaseModel, set[tuple[str, str]]], None],
    job: CognitiveJob,
    plan: SupportPlan,
    budget: Budget,
) -> tuple[SupportPlan | None, str]:
    """Verify a candidate plan remains valid against newer user turns before publication."""
    rt = core.sessions[job.session_id]
    with core.user_lock(job.user_key), rt.lock:
        state = rt.state.model_copy(deep=True)
        invalid = plan_invalid_reason(
            plan,
            state,
            store.revisions(job.user_key),
            store.memory_items(job.user_key),
        )
    if invalid:
        return None, invalid
    if state.user_turns == job.source_user_index:
        return plan, "ready"
    rows = store.query(
        "SELECT id,text FROM turns WHERE session_id=? AND role='user' AND id>? AND id<=? ORDER BY id",
        (job.session_id, job.source_turn_id, state.latest_turn_id),
    )
    delta, _ = agents.call(
        job,
        "delta",
        DeltaResult,
        {"candidate": plan.model_dump(mode="json"), "new_turns": rows},
        budget,
    )
    validate(job, delta, {("user_turn", str(r["id"])) for r in rows})
    if delta.verdict != "compatible":
        return None, "delta_" + delta.verdict
    return plan.model_copy(
        update={"checked_through_user_index": state.user_turns}
    ), "delta_compatible"


def _run_analysis_and_catalog(
    deps: CognitionDeps,
    job: CognitiveJob,
    state: SessionState,
    payload: dict[str, Any],
    allowed: set[tuple[str, str]],
    budget: Budget,
    artifacts: dict[str, Any],
) -> tuple[SituationAssessment, StrategySelection, list[dict], list[dict], str]:
    analysis, _ = deps.agents.call(job, "analysis", SituationAssessment, payload, budget)
    deps.validate(job, analysis, allowed)
    artifacts["analysis"] = analysis
    if analysis.risk_review_requested:
        deps.core.request_risk_review(job.session_id, job.source_turn_id)

    candidates = (*analysis.memory_candidates, *analysis.boundary_candidates)
    if candidates:
        grounded, _, consolidation_review = deps.grounder.filter(
            job, candidates, (), payload, budget
        )
        artifacts["candidates"] = grounded
        artifacts["consolidation_review"] = consolidation_review

    user_text = " ".join(row["text"] for row in payload["history"] if row["role"] == "user")
    recent_user_text = " ".join(
        row["text"] for row in payload["history"][-6:] if row["role"] == "user"
    )
    support_feedback = tuple(
        item
        for item in deps.store.memory_items(state.user_key)
        if item.kind == "support_experience"
    )
    selection = deps.catalog.select(analysis, state, user_text, support_feedback=support_feedback)
    strategy_cards = deps.catalog.project(selection)
    exercises = deps.catalog.exercises(
        analysis, state, recent_user_text, support_feedback=support_feedback
    )
    deps.store.record_strategy_selection(job.job_id, selection)
    return analysis, selection, strategy_cards, exercises, user_text


def _run_planner_critic_loop(
    deps: CognitionDeps,
    job: CognitiveJob,
    state: SessionState,
    payload: dict[str, Any],
    bundle: MemoryBundle,
    allowed: set[tuple[str, str]],
    budget: Budget,
    analysis: SituationAssessment,
    brief: ReviewBrief | None,
    selection: StrategySelection,
    strategy_cards: list[dict],
    exercises: list[dict],
    user_text: str,
) -> tuple[PlanCandidate, str, int, str, str | None]:
    exercise_ids = {item["id"] for item in exercises}
    planner_input: dict[str, Any] = {
        **payload,
        "analysis": analysis.model_dump(mode="json"),
        "cards": strategy_cards,
        "catalog_version": selection.catalog_version,
        "exercises": exercises,
    }
    if brief is not None:
        planner_input["user_advocate"] = brief.model_dump(mode="json")

    candidate_id = uuid.uuid4().hex
    review_id: str | None = None
    review_status = "not_required"
    active_plan = deps.store.active_support_plan(job.session_id)
    protects_active_offer = bool(
        state.stage == Stage.permission
        and active_plan
        and active_plan.review_status == "approved"
        and active_plan.objective in ("invite_action", "invite_exercise")
        and active_plan.topic_revision == job.topic_revision
        and not (set(job.triggers) & REPAIR_TRIGGERS or "topic_changed" in job.triggers)
    )

    for version in (1, 2):
        candidate, _ = deps.agents.call(
            job,
            "planner",
            PlanCandidate,
            planner_input,
            budget,
            candidate_version=version,
        )
        deps.validate(job, candidate, allowed)
        _validate_candidate_actions(candidate, deps.config, selection, exercise_ids)
        local_issues = _candidate_local_issues(candidate, bundle, user_text)
        if job.kind == "routine":
            if local_issues:
                raise ValueError("Routine candidate contradicts its constraints")
            if candidate.objective not in NON_ACTION or candidate.candidate_actions:
                raise ValueError("Routine cannot propose action/information")
            return candidate, candidate_id, version, review_status, review_id

        if (
            version == 1
            and candidate.objective in NON_ACTION
            and not candidate.candidate_actions
            and not local_issues
            and not protects_active_offer
        ):
            return candidate, candidate_id, version, "fast_path_non_action", review_id

        review_input = {
            **payload,
            "analysis": analysis.model_dump(mode="json"),
            "brief": brief.model_dump(mode="json") if brief is not None else {},
            "candidate_id": candidate_id,
            "candidate_version": version,
            "candidate": candidate.model_dump(mode="json"),
            "cards": strategy_cards,
            "exercises": exercises,
            "server_checks": local_issues,
        }
        review, review_id = deps.agents.call(
            job,
            "critic",
            ReviewResult,
            review_input,
            budget,
            candidate_version=version,
        )
        deps.validate(job, review, allowed)
        if review.candidate_id != candidate_id or review.candidate_version != version:
            raise ValueError("Review candidate/version mismatch")

        if local_issues:
            if version == 1 and review.verdict in ("approve", "revise"):
                planner_input = {
                    **planner_input,
                    "previous_candidate": candidate.model_dump(mode="json"),
                    "required_changes": (*review.required_changes, *local_issues),
                }
                continue
            raise ValueError("Final candidate contradicts its constraints")

        if review.verdict == "approve" and not any(i.severity == "blocking" for i in review.issues):
            return candidate, candidate_id, version, "approved", review_id

        if review.verdict == "revise" and review.surgical_patch is not None:
            patched = apply_surgical_patch(candidate, review.surgical_patch)
            try:
                _validate_candidate_actions(patched, deps.config, selection, exercise_ids)
            except ValueError as exc:
                patch_issues = [str(exc)]
            else:
                patch_issues = _candidate_local_issues(patched, bundle, user_text)
            if not patch_issues:
                return patched, candidate_id, version, "approved", review_id
            if version == 1:
                planner_input = {
                    **planner_input,
                    "previous_candidate": candidate.model_dump(mode="json"),
                    "required_changes": (*review.required_changes, *patch_issues),
                }
                continue
            raise ValueError("Surgical patch produced invalid candidate")

        if review.verdict == "revise" and version == 1:
            planner_input = {
                **planner_input,
                "previous_candidate": candidate.model_dump(mode="json"),
                "required_changes": review.required_changes,
            }
            continue
        raise ValueError("Review did not approve exact final candidate")

    raise ValueError("Review did not approve exact final candidate")


def run_deliberation_workflow(
    deps: CognitionDeps,
    job: CognitiveJob,
    state: SessionState,
    payload: dict[str, Any],
    bundle: MemoryBundle,
    allowed: set[tuple[str, str]],
    budget: Budget,
    cancel: Event,
    artifacts: dict[str, Any] | None = None,
) -> DeliberationOutcome:
    """Execute routine or deliberation role pipeline and delta check."""
    artifacts = artifacts if artifacts is not None else {}
    brief_future = (
        deps.brief_pool.submit(deps.agents.call, job, "brief", ReviewBrief, payload, budget)
        if job.kind == "deliberation"
        else None
    )
    try:
        analysis, selection, strategy_cards, exercises, user_text = _run_analysis_and_catalog(
            deps, job, state, payload, allowed, budget, artifacts
        )
        brief = None
        if brief_future is not None:
            brief, _ = brief_future.result(timeout=max(0, budget.deadline - time.monotonic()))
            deps.validate(job, brief, allowed)

        candidate, candidate_id, version, review_status, review_id = _run_planner_critic_loop(
            deps,
            job,
            state,
            payload,
            bundle,
            allowed,
            budget,
            analysis,
            brief,
            selection,
            strategy_cards,
            exercises,
            user_text,
        )
        dependencies = {str(r.id) for r in evidence_in((candidate, analysis)) if r.kind == "memory"}
        plan = SupportPlan(
            **candidate.model_dump(),
            plan_id=candidate_id,
            version=job.base_plan_version + 1,
            candidate_version=version,
            user_key=job.user_key,
            session_id=job.session_id,
            topic_revision=job.topic_revision,
            source_turn_id=job.source_turn_id,
            source_user_index=job.source_user_index,
            checked_through_user_index=job.source_user_index,
            policy_revision=job.policy_revision,
            base_plan_version=job.base_plan_version,
            boundary_revision=job.boundary_revision,
            memory_dependency_versions=tuple(
                (m.memory_id, m.version)
                for m in (*bundle.items, *bundle.boundaries)
                if m.memory_id in dependencies
            ),
            created_at=job.queued_at,
            valid_until=job.queued_at
            + timedelta(seconds=deps.config.settings.cognition.plan_ttl_s),
            max_user_turn_delta=deps.config.settings.cognition.plan_turn_delta,
            review_status=review_status,
            review_run_id=review_id,
            strategy_selection=selection,
        )
        checked_plan, plan_reason = check_delta_compatibility(
            deps.core, deps.store, deps.agents, deps.validate, job, plan, budget
        )
        return DeliberationOutcome(plan=checked_plan, plan_reason=plan_reason)
    finally:
        deps.drain_brief(brief_future, cancel)
