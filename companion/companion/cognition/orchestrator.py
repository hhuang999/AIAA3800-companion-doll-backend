"""Cognition facade coordinating job capture, workflow execution, and publication."""

from __future__ import annotations

import json
import logging
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from typing import TYPE_CHECKING, Any

from openai import APIError, APITimeoutError
from pydantic import BaseModel

from companion.content.catalog import StrategyCatalog
from companion.core.models import SessionState
from companion.memory.models import MemoryBundle
from companion.memory.service import MemoryService

from .agents import Agents
from .base import utcnow
from .budget import Budget, BudgetExceeded, JobCancelled
from .consolidation import ConsolidationGrounder, validate_summary_sources
from .models import CognitiveJob, Consolidation, JobKind
from .publisher import publish_job_result
from .scheduler import CognitiveScheduler
from .workflows import (
    CognitionDeps,
    evidence_in,
    run_consolidation_workflow,
    run_deliberation_workflow,
)

if TYPE_CHECKING:
    from companion.core.api import CompanionCore

logger = logging.getLogger(__name__)


class Cognition:
    def __init__(self, core: CompanionCore) -> None:
        self.core, self.store, self.config = core, core.store, core.config
        factory = getattr(core.llm, "background_client", None)
        self.llm = factory() if factory else core.llm
        self.agents = Agents(core.config, core.store, self.llm)
        self.grounder = ConsolidationGrounder(self.agents)
        self.catalog = StrategyCatalog(self.config)
        self.brief_pool = ThreadPoolExecutor(
            max_workers=core.config.settings.pools.reasoner_workers,
            thread_name_prefix="independent-brief",
        )
        self.memory = MemoryService(self.store, self.config.settings.runtime.timezone)
        self.deps = CognitionDeps(
            core=self.core,
            store=self.store,
            config=self.config,
            agents=self.agents,
            grounder=self.grounder,
            catalog=self.catalog,
            brief_pool=self.brief_pool,
            validate=self._validate,
            drain_brief=self._drain_brief,
        )
        self.scheduler = CognitiveScheduler(self.config, self.store, self.capture, self.run)

    def capture(
        self,
        user_key: str,
        session_id: str,
        kind: JobKind,
        triggers: tuple[str, ...],
        priority: int,
    ) -> CognitiveJob | None:
        rt = self.core.sessions.get(session_id)
        if rt is None:
            return None
        with self.core.user_lock(user_key), rt.lock:
            s = rt.state
            if user_key in self.core.purging or (
                kind != "end_consolidation" and (s.lifecycle != "active" or s.mode == "crisis")
            ):
                return None
            previous = (
                self.store.query(
                    "SELECT job_id,data FROM cognitive_jobs WHERE session_id=? AND kind='end_consolidation' ORDER BY queued_at DESC LIMIT 1",
                    (session_id,),
                )
                if kind == "end_consolidation"
                else []
            )
            return CognitiveJob(
                job_id=uuid.uuid4().hex,
                user_key=user_key,
                session_id=session_id,
                kind=kind,
                triggers=triggers,
                source_turn_id=s.latest_turn_id,
                source_user_index=s.user_turns,
                topic_revision=s.topic_revision,
                policy_revision=s.policy_revision,
                boundary_revision=self.store.revisions(user_key)["boundary_revision"],
                base_plan_version=s.support_plan_version,
                priority=priority,
                epoch=self.core.user_epochs.get(user_key, 0),
                retry_of=previous[0]["job_id"] if previous else None,
                attempt=json.loads(previous[0]["data"])["attempt"] + 1 if previous else 1,
                budget_limits={
                    **getattr(self.config.settings.cognition, kind).model_dump(),
                    "deadline_s": self.config.settings.timing.reasoner_timeout_s,
                },
            )

    def _payload(
        self, job: CognitiveJob, state: SessionState
    ) -> tuple[dict[str, Any], MemoryBundle, set[tuple[str, str]]]:
        history = self.store.history(
            job.session_id, job.source_turn_id, self.config.settings.dialogue.reasoner_context_turns
        )
        bundle = self.memory.retrieve(
            state, " ".join(r["text"] for r in history if r["role"] == "user"), budget=2200
        )
        events = self.store.query(
            "SELECT data FROM interaction_events WHERE user_key=? AND session_id=? AND (turn_id<=? OR turn_id IS NULL) AND event_type NOT LIKE 'playback_%' ORDER BY recorded_at DESC LIMIT 6",
            (job.user_key, job.session_id, job.source_turn_id),
        )
        turn_policies = self.store.query(
            "SELECT data FROM turn_policies WHERE turn_id=?", (job.source_turn_id,)
        )
        turn_emotions = (
            json.loads(turn_policies[0]["data"]).get("emotions", []) if turn_policies else []
        )
        prior_policy_rows = self.store.query(
            "SELECT turn_id,data FROM turn_policies WHERE session_id=? AND turn_id<? ORDER BY turn_id DESC LIMIT 4",
            (job.session_id, job.source_turn_id),
        )
        prior_emotions = []
        for row in reversed(prior_policy_rows):
            emotions = json.loads(row["data"]).get("emotions", [])
            if emotions:
                prior_emotions.append({"turn_id": row["turn_id"], "emotions": emotions})
        payload: dict[str, Any] = {
            "history": [{"id": r["id"], "role": r["role"], "text": r["text"]} for r in history],
            "state": {
                "stage": state.stage.value,
                "mode": state.mode,
                "pending_offer": state.pending_offer.model_dump(mode="json")
                if state.pending_offer
                else None,
            },
            "emotions": turn_emotions,
            "prior_emotions": prior_emotions,
            "memory": [
                m.model_dump(
                    mode="json",
                    include={
                        "memory_id",
                        "version",
                        "kind",
                        "key",
                        "value",
                        "scope",
                        "scope_ref",
                        "expires_at",
                        "mention_policy",
                        "boundary_rule",
                        "target",
                        "support",
                        "feedback_valence",
                    },
                )
                for m in (*bundle.boundaries, *bundle.items)
            ],
            "feedback": [
                {
                    key: value
                    for key, value in json.loads(r["data"]).items()
                    if key
                    in {
                        "event_id",
                        "event_type",
                        "origin",
                        "turn_id",
                        "output_id",
                        "support_plan_id",
                        "payload",
                    }
                }
                for r in events
            ],
            "kind": job.kind,
            "today": self.core.today(),
            "final_turn_id": job.source_turn_id,
        }
        allowed = {("user_turn", str(r["id"])) for r in history if r["role"] == "user"}
        allowed.update(("memory", m.memory_id) for m in (*bundle.boundaries, *bundle.items))
        allowed.update(("interaction_event", e["event_id"]) for e in payload["feedback"])
        return payload, bundle, allowed

    def _validate(self, job: CognitiveJob, value: BaseModel, allowed: set[tuple[str, str]]) -> None:
        self.store.validate_refs(job.user_key, tuple(evidence_in(value)), allowed)
        if isinstance(value, Consolidation):
            validate_summary_sources(value)

    def _drain_brief(self, brief_future: Future | None, cancel: Event) -> None:
        if brief_future is None or brief_future.done():
            return
        try:
            # Keep the per-user slot occupied until an actual HTTP call exits.
            brief_future.result()
        except (
            TimeoutError,
            APITimeoutError,
            APIError,
            BudgetExceeded,
            JobCancelled,
            ValueError,
            RuntimeError,
            OSError,
        ) as error:
            logger.debug(
                "Background brief cleanup (%s): %s",
                "cancelled" if cancel.is_set() else "exit",
                type(error).__name__,
            )

    def run(self, job: CognitiveJob, cancel: Event) -> None:
        rt = self.core.sessions.get(job.session_id)
        if rt is None:
            self.store.finish_job(job.job_id, "cancelled", error="session_removed")
            return
        budget = Budget(
            getattr(self.config.settings.cognition, job.kind),
            self.config.settings.timing.reasoner_timeout_s,
            cancel,
        )
        artifacts: dict[str, Any] = {
            "analysis": None,
            "candidates": (),
            "consolidation_review": None,
        }
        plan = None
        summary = None
        followups: tuple[Any, ...] = ()
        plan_reason = "not_produced"
        try:
            with self.core.user_lock(job.user_key), rt.lock:
                state = rt.state.model_copy(deep=True)
                if job.kind != "end_consolidation":
                    # Freeze at execution, after the preceding serial job committed.
                    job = job.model_copy(
                        update={
                            "source_turn_id": state.latest_turn_id,
                            "source_user_index": state.user_turns,
                            "topic_revision": state.topic_revision,
                            "policy_revision": state.policy_revision,
                            "base_plan_version": state.support_plan_version,
                            "boundary_revision": self.store.revisions(job.user_key)[
                                "boundary_revision"
                            ],
                            "status": "running",
                            "started_at": utcnow(),
                        }
                    )
                    with self.store.transaction() as db:
                        db.execute(
                            "UPDATE cognitive_jobs SET data=?,source_turn_id=? WHERE job_id=?",
                            (job.model_dump_json(), job.source_turn_id, job.job_id),
                        )
                # Queue captures are immutable. Never relabel old evidence as a new source.
                state.latest_turn_id = job.source_turn_id
                state.user_turns = job.source_user_index
                rt.state.last_reasoner_user_index = max(
                    rt.state.last_reasoner_user_index, job.source_user_index
                )
            payload, bundle, allowed = self._payload(job, state)
            if job.kind in ("memory", "end_consolidation"):
                candidates, followups, summary, consolidation_review = run_consolidation_workflow(
                    job, payload, allowed, self.agents, self.grounder, self._validate, budget
                )
                artifacts["candidates"] = candidates
                artifacts["consolidation_review"] = consolidation_review
            else:
                outcome = run_deliberation_workflow(
                    self.deps,
                    job,
                    state,
                    payload,
                    bundle,
                    allowed,
                    budget,
                    cancel,
                    artifacts=artifacts,
                )
                plan, plan_reason = outcome.plan, outcome.plan_reason
            consolidation_review = artifacts["consolidation_review"]
            if not consolidation_review or consolidation_review["status"] != "unavailable":
                budget.check()
            elif cancel.is_set():
                raise JobCancelled("Job cancelled")
            publish_job_result(
                self.core,
                self.store,
                self.memory,
                job,
                state,
                plan,
                artifacts["analysis"],
                artifacts["candidates"],
                summary,
                allowed,
                plan_reason,
                budget,
                followups=followups,
                consolidation_review=consolidation_review,
            )
            if (
                job.kind in ("routine", "deliberation")
                and plan is None
                and plan_reason.startswith("delta_")
            ):
                current = self.core.sessions.get(job.session_id)
                if current and current.state.latest_turn_id > job.source_turn_id:
                    self.scheduler.submit(job.user_key, job.session_id, "delta_refresh")
        except Exception as error:
            status = (
                "cancelled"
                if isinstance(error, JobCancelled) or cancel.is_set()
                else "timed_out"
                if isinstance(error, (TimeoutError, APITimeoutError))
                else "rejected"
                if isinstance(error, (ValueError, BudgetExceeded))
                else "failed"
            )
            if status == "cancelled":
                logger.debug("Cognitive job %s cancelled", job.job_id)
            else:
                logger.exception("Cognitive job %s failed", job.job_id)
            # Sourced independent memories survive plan rejection/timeout, never cancellation.
            if artifacts["candidates"] and status != "cancelled":
                publish_job_result(
                    self.core,
                    self.store,
                    self.memory,
                    job,
                    state,
                    None,
                    artifacts["analysis"],
                    artifacts["candidates"],
                    None,
                    allowed,
                    type(error).__name__ + ":" + str(error)[:240],
                    budget,
                    failure_status=status,
                    consolidation_review=artifacts["consolidation_review"],
                )
            else:
                self.store.finish_job(
                    job.job_id,
                    status,
                    error=type(error).__name__ + ":" + str(error)[:240],
                    result={"budget": budget.report()},
                )
            if job.kind == "end_consolidation":
                self.store.fail_end(job.session_id, type(error).__name__)
                with self.core.user_lock(job.user_key), rt.lock:
                    rt.state.lifecycle = "closed"
                with self.core.registry_lock:
                    self.core.sessions.pop(job.session_id, None)

    def close(self) -> None:
        self.scheduler.close()
        self.brief_pool.shutdown(wait=True)
