"""L1/L2 risk handling, crisis takeover, output gating, and webhook notifications."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor, wait
from concurrent.futures import TimeoutError as FutureTimeout
from typing import TYPE_CHECKING

from .models import OutputEvent, PlaybackPlan, PlaybackSegment, RiskResult, Stage, TurnContext
from .nlu import detect_language
from .runtime import SessionRuntime

if TYPE_CHECKING:
    from .api import CompanionCore

logger = logging.getLogger(__name__)
RANK = {"none": 0, "watch": 1, "high": 2}


class RiskCoordinator:
    """Coordinates risk classification results, crisis templates, output gating, and alerts."""

    def __init__(self, core: CompanionCore) -> None:
        self.core = core
        self._notifications = (
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="risk-notify")
            if core.config.settings.alert_webhook
            else None
        )
        self._notify_lock = threading.Lock()
        self._notification_futures: set[Future] = set()

    def valid(self, runtime: SessionRuntime, context: TurnContext) -> bool:
        state = runtime.state
        return (
            state.lifecycle == "active"
            and not runtime.persistence_failed
            and state.mode != "crisis"
            and state.generation == context.generation
            and not runtime.cancels[context.turn_id].is_set()
        )

    def gate(self, runtime: SessionRuntime, context: TurnContext) -> bool:
        future = runtime.risk_futures.get(context.turn_id)
        if future is not None:
            try:
                result = future.result(
                    timeout=max(
                        0,
                        context.t0
                        + self.core.config.settings.timing.gate_timeout_ms / 1000
                        - time.monotonic(),
                    )
                )
                self.risk_result(
                    context.session_id,
                    context.turn_id,
                    result,
                    runtime.metrics[context.turn_id].get("risk_l2_ms", 0),
                )
            except FutureTimeout:
                runtime.metrics[context.turn_id]["gate_pending"] = True
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            if not self.valid(runtime, context):
                return False
            runtime.metrics[context.turn_id].setdefault(
                "gate_release_ms", (time.monotonic() - context.t0) * 1000
            )
            return True

    def risk_result(self, session_id: str, turn_id: int, risk: RiskResult, elapsed: float) -> None:
        with self.core.registry_lock:
            runtime = self.core.sessions.get(session_id)
        if runtime is None:
            rows = self.core.store.query(
                "SELECT user_key FROM sessions WHERE session_id=?", (session_id,)
            )
            if rows and rows[0]["user_key"] not in self.core.purging:
                self.core.store.update_turn(
                    turn_id,
                    latency={
                        "risk_l2_ms": elapsed,
                        "risk_status": risk.status,
                        "risk_model_level": risk.level,
                    },
                )
                if risk.level != "none":
                    event_id = self.core.store.record_risk(
                        session_id, turn_id, risk, {"risk_l2_ms": elapsed}
                    )
                    self._notify_risk(event_id, risk)
            return
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            if runtime.state.user_key in self.core.purging:
                return
            previous = runtime.risks.get(turn_id, RiskResult())
            metrics = runtime.metrics.get(turn_id, {})
            if risk.source == "model":
                metrics.update(
                    risk_l2_ms=elapsed, risk_status=risk.status, risk_model_level=risk.level
                )
            if RANK[risk.level] < RANK[previous.level]:
                self.core.store.update_turn(turn_id, latency=dict(metrics))
                return
            delivery = (turn_id, risk.level, risk.source, risk.status)
            if delivery in runtime.risk_deliveries:
                return
            runtime.risk_deliveries.add(delivery)
            runtime.risks[turn_id] = risk
            active = runtime.state.lifecycle == "active"
            first = risk.level == "high" and runtime.state.mode != "crisis" and active
            if first:
                runtime.state.mode = "crisis"
                runtime.state.policy_revision += 1
                runtime.state.active_support_plan_id = None
                self.core.store.invalidate_plans(session_id)
                runtime.state.state_revision += 1
                runtime.state.generation += 1
                runtime.state.pending_offer = None
                runtime.state.active_plan_id = None
                runtime.state.resume_script_id = None
                for cancel in runtime.cancels.values():
                    cancel.set()
                port, generation = runtime.port, runtime.state.generation
            else:
                port, generation = None, runtime.state.generation
        if first:
            self.core.reasoner.cancel_user(runtime.state.user_key, session_id, "risk_high")
            if port:
                port.cancel_before(session_id, generation)
            self.core.store.cancel_outputs(session_id, generation)
            self.crisis_reply(runtime, runtime.contexts[turn_id], first=True)
            metrics["crisis_dispatch_ms"] = (
                time.monotonic() - runtime.contexts[turn_id].t0
            ) * 1000 - elapsed
        if risk.level != "none":
            event_id = self.core.store.record_risk(session_id, turn_id, risk, dict(metrics))
            self._notify_risk(event_id, risk)
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            self.core.store.save_state(runtime.state)
            self.core.store.update_turn(turn_id, latency=dict(metrics))
            if first:
                self.core.store.update_turn(turn_id, mode="crisis")
        if risk.level == "watch" and active and runtime.state.mode != "crisis":
            ctx = runtime.contexts.get(turn_id)
            already_deliberating = bool(
                ctx
                and any(t in ("ask_for_help", "missing_card", "cry") for t in ctx.trigger_reasons)
            )
            permission_agree = bool(
                runtime.state.stage in (Stage.permission, Stage.action)
                and ctx
                and self.core.machine.matches("agree", ctx.text)
            )
            if not already_deliberating and not permission_agree:
                self.core.reasoner.submit(runtime.state.user_key, session_id, "risk_watch")

    def request_risk_review(self, session_id: str, turn_id: int) -> None:
        runtime = self.core.sessions.get(session_id)
        if runtime is None:
            return
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            if (
                runtime.state.lifecycle != "active"
                or runtime.state.mode == "crisis"
                or turn_id in runtime.risk_reviews
                or runtime.state.user_key in self.core.purging
            ):
                return
            runtime.risk_reviews.add(turn_id)
        rows = self.core.store.query(
            "SELECT text FROM turns WHERE id=? AND session_id=? AND role='user'",
            (turn_id, session_id),
        )
        if rows:
            self.core.risk.classify(
                rows[0]["text"],
                [],
                lambda result, elapsed: self.risk_result(session_id, turn_id, result, elapsed),
            )

    def _notify_risk(self, event_id: int, risk: RiskResult) -> None:
        url = self.core.config.settings.alert_webhook
        if not url or not self._notifications:
            return

        # Notifications run outside the critical output path and have a bounded timeout.
        def send() -> None:
            import httpx

            rows = self.core.store.query(
                "SELECT r.session_id, s.user_key, r.created_at "
                "FROM risk_events r JOIN sessions s USING(session_id) WHERE r.id=?",
                (event_id,),
            )
            row = rows[0] if rows else {}
            payload = {
                "event_id": event_id,
                "session_id": row.get("session_id"),
                "user_key": row.get("user_key"),
                "level": risk.level,
                "category": risk.category,
                "source": risk.source,
                "reason": risk.reason,
                "created_at": row.get("created_at"),
            }
            status = "failed"
            for attempt in range(2):
                try:
                    response = httpx.post(url, json=payload, timeout=3)
                    response.raise_for_status()
                    status = "sent"
                    break
                except httpx.HTTPError:
                    if attempt == 0:
                        time.sleep(0.2)
                    else:
                        logger.warning("Risk webhook failed for event %s", event_id)
            with self.core.store.transaction() as db:
                db.execute(
                    "UPDATE risk_events SET notification_status=? WHERE id=?", (status, event_id)
                )

        future = self._notifications.submit(send)
        with self._notify_lock:
            self._notification_futures.add(future)
        future.add_done_callback(self._discard_notification)

    def _discard_notification(self, future: Future) -> None:
        with self._notify_lock:
            self._notification_futures.discard(future)

    def wait_notifications(self, timeout: float = 5.0) -> bool:
        with self._notify_lock:
            futures = list(self._notification_futures)
        return not wait(futures, timeout=timeout).not_done if futures else True

    def crisis_reply(self, runtime: SessionRuntime, context: TurnContext, *, first: bool) -> None:
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            state = runtime.state
            if context.turn_id in runtime.crisis_sent or state.lifecycle != "active":
                return
            runtime.crisis_sent.add(context.turn_id)
            lang = detect_language(
                context.text, fallback=self.core.config.settings.runtime.language
            )
            templates = self.core.config.localized_crisis(lang)
            if context.kind == "idle_end":
                text = templates["closing"]
            elif first:
                text = templates["opening"]
            else:
                state.crisis_turns += 1
                text = templates["responses"][
                    (state.crisis_turns - 1) % len(templates["responses"])
                ]
                if state.crisis_turns % 3 == 0:
                    text += templates["resources"]
            event = OutputEvent(
                output_id=uuid.uuid4().hex,
                session_id=state.session_id,
                turn_id=context.turn_id,
                generation=state.generation,
                type="crisis_plan",
                text=text,
                emoji=templates["emoji"],
                plan=PlaybackPlan(script_id="crisis", segments=(PlaybackSegment(text=text),)),
                purpose="idle_end" if context.kind == "idle_end" else "crisis",
                template_version=templates["version"],
            )
        self.core.dispatch(event)

    def shutdown(self) -> None:
        if self._notifications:
            self._notifications.shutdown(wait=True)
