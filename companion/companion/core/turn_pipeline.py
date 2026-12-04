"""Turn ingestion, policy framing, response streaming, dispatch, and lifecycle transitions."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from typing import TYPE_CHECKING

from companion.cognition.models import EventPayload, TurnPolicyFrame, Usage
from companion.cognition.policy import (
    advice_blocked_for_turn,
    build_turn_policy,
    exercise_eligibility,
    plan_invalid_reason,
)
from companion.content.models import SupportReference

from .emotion import (
    AffectTrajectory,
    EmotionRecord,
    SubtextCue,
    active_self_emotions,
    compute_affect_trajectory,
    denied_emotions,
    parse_contextual_emotions,
    parse_subtext_cues,
)
from .helpers import recent_user_context, resolve_emoji, resolve_opening
from .models import (
    InputKind,
    OutputEvent,
    PendingOffer,
    PlaybackEvent,
    RiskResult,
    SessionState,
    Snapshot,
    Stage,
    TurnContext,
    TurnSignals,
)
from .nlu import detect_language
from .runtime import OutputPort, SessionRuntime
from .talker import compute_question_budget, strip_questions

if TYPE_CHECKING:
    from companion.memory.service import MemoryService

    from .api import CompanionCore
    from .risk_coordinator import RiskCoordinator

logger = logging.getLogger(__name__)
_OFFER_TALKER_DIRECTIVES = ("action_offer", "exercise_offer", "offer_expired")
_OFFER_ID_DIRECTIVES = ("action_offer", "exercise_offer", "resume_offer")


class TurnPipeline:
    """Executes the deterministic Core turn loop, output dispatch, playback, and interrupts."""

    def __init__(
        self,
        core: CompanionCore,
        *,
        risk_coordinator: RiskCoordinator | None = None,
        memory: MemoryService | None = None,
    ) -> None:
        self.core = core
        self.risk_coordinator = risk_coordinator or core._risk_coordinator
        self.memory = memory or core.cognition.memory

    def recover(self) -> None:
        """Recover durable sessions at startup while this Core owns the writer lease."""
        for row in self.core.store.recover():
            state = SessionState.model_validate_json(row["state"])
            state.lifecycle = "ending"
            state.latest_turn_id = row["final_turn_id"] or 0
            snapshot = Snapshot(session_id=state.session_id, user_key=state.user_key)
            self.core.sessions[state.session_id] = SessionRuntime(state, snapshot, None)
            self.core.reasoner.submit(state.user_key, state.session_id, "process_restart", "end")

    def bind_output(self, session_id: str, device_id: str, output: OutputPort) -> None:
        if not session_id or not device_id:
            raise ValueError("Session and device identifiers are required")
        with self.core.registry_lock:
            if self.core.closing or device_id in self.core.purging:
                raise RuntimeError("Core is closing or user is being purged")
            if session_id in self.core.sessions:
                runtime = self.core.sessions[session_id]
                if runtime.state.user_key != device_id or runtime.state.lifecycle != "active":
                    raise ValueError("Session identity/lifecycle mismatch")
                runtime.port = output
                return
            if self.core.store.query("SELECT 1 FROM sessions WHERE session_id=?", (session_id,)):
                raise ValueError("A reconnect must use a new session_id")
            state = SessionState(
                session_id=session_id, user_key=device_id, started_mono=time.monotonic()
            )
            self.core.store.create_session(state)
            snapshot = Snapshot(
                session_id=session_id,
                user_key=device_id,
                core_memory=self.core.store.core_memory(device_id, self.core.today()),
            )
            self.core.sessions[session_id] = SessionRuntime(state, snapshot, output)

    def on_input(
        self,
        session_id: str,
        input_id: str,
        text: str,
        signals: TurnSignals,
        kind: InputKind = "user",
    ) -> int:
        runtime = self.core.sessions[session_id]
        if runtime.persistence_failed:
            raise RuntimeError("Session stopped after a persistence failure; reconnect")
        previous_snapshot = runtime.snapshot
        try:
            return self._on_input(session_id, input_id, text, signals, kind)
        except sqlite3.Error:
            with self.core.user_lock(runtime.state.user_key), runtime.lock:
                runtime.snapshot = previous_snapshot
                runtime.persistence_failed = True
                for cancel in runtime.cancels.values():
                    cancel.set()
                port, cancel_gen = runtime.port, runtime.state.generation + 1
            if port:
                port.cancel_before(session_id, cancel_gen)
            raise

    def _compute_affect_context(
        self,
        session_id: str,
        turn_id: int,
        text: str,
        signals: TurnSignals,
        kind: InputKind,
        state: SessionState,
    ) -> tuple[tuple[EmotionRecord, ...], tuple[SubtextCue, ...], AffectTrajectory]:
        if kind != "user":
            return (), (), state.affect_trajectory
        turn_emotions = parse_contextual_emotions(text, signals, turn_id)
        subtext_cues = parse_subtext_cues(text, turn_emotions, signals)
        prior_rows = self.core.store.query(
            "SELECT tp.data FROM turn_policies tp JOIN turns t ON t.id=tp.turn_id "
            "WHERE tp.session_id=? AND t.role='user' AND tp.turn_id<? ORDER BY tp.turn_id ASC",
            (session_id, turn_id),
        )
        prior_emotions = [
            tuple(
                EmotionRecord.model_validate(item)
                for item in json.loads(row["data"]).get("emotions", ())
            )
            for row in prior_rows
        ]
        affect_trajectory = compute_affect_trajectory(
            prior_emotions, turn_emotions, subtext_cues, signals
        )
        state.affect_trajectory = affect_trajectory
        return turn_emotions, subtext_cues, affect_trajectory

    def _update_snapshot_constraints(
        self,
        runtime: SessionRuntime,
        state: SessionState,
        plan,
        policy: TurnPolicyFrame,
        text: str,
        recent_text: str,
        prior_offer: PendingOffer | None,
        exercise_ids: tuple[str, ...],
    ) -> None:
        if policy.selection_reason == "unchecked_delta_non_action" and not prior_offer:
            runtime.snapshot = runtime.snapshot.model_copy(
                update={
                    "allowed_cards": (),
                    "preferred_card": None,
                    "offer_exercise": runtime.snapshot.offer_exercise
                    and runtime.snapshot.preferred_exercise in exercise_ids,
                    "stage_proposal": None,
                }
            )
        if policy.selection_reason == "verified":
            allowed = tuple(
                c for c in runtime.snapshot.allowed_cards if c in policy.allowed_action_ids
            )
        elif policy.active_boundaries:
            allowed = tuple(
                c
                for c in runtime.snapshot.allowed_cards
                if not advice_blocked_for_turn(
                    policy,
                    text,
                    recent_text=recent_text,
                    action_id=c,
                    action_kind="card",
                    config=self.core.config,
                )
            )
        else:
            return
        runtime.snapshot = runtime.snapshot.model_copy(
            update={
                "allowed_cards": allowed,
                "preferred_card": runtime.snapshot.preferred_card
                if runtime.snapshot.preferred_card in allowed
                else None,
            }
        )

    def _advance_normal_user_turn(
        self,
        runtime: SessionRuntime,
        state: SessionState,
        turn_id: int,
        text: str,
        recent_text: str,
        signals: TurnSignals,
        plan,
        policy: TurnPolicyFrame,
        turn_emotions: tuple[EmotionRecord, ...],
        control_triggers: tuple[str, ...],
        control_changed: bool,
    ) -> tuple[str | None, tuple[str, ...]]:
        prior_offer = state.pending_offer.model_copy(deep=True) if state.pending_offer else None
        unchecked_inputs = self.core.store.query(
            "SELECT text,signals FROM turns WHERE session_id=? AND role='user' "
            "ORDER BY id DESC LIMIT ?",
            (
                state.session_id,
                max(0, state.user_turns - plan.checked_through_user_index)
                if plan and policy.selection_reason == "unchecked_delta_non_action"
                else 0,
            ),
        )
        exercise_ids, exercise_conditions_current = exercise_eligibility(
            plan,
            policy,
            unchecked_inputs,
            self.core.machine.matches,
            current_text=text,
            recent_text=recent_text,
            config=self.core.config,
        )
        exercise_pending = (
            runtime.snapshot.offer_exercise
            or state.resume_script_id
            or (prior_offer and prior_offer.kind in ("exercise", "resume_exercise"))
        )
        # Only a consent-only delta may carry reviewed exercise conditions forward.
        self._update_snapshot_constraints(
            runtime, state, plan, policy, text, recent_text, prior_offer, exercise_ids
        )
        prefs = self.memory.get_companionship_preferences(state.user_key)
        exhausted_turn = any(r.emotion == "exhaustion" for r in active_self_emotions(turn_emotions))
        result = self.core.machine.apply_rules(
            state,
            text,
            signals,
            runtime.snapshot,
            allowed_exercise_ids=exercise_ids,
            exercise_conditions_current=exercise_conditions_current,
            listen_only_default=bool(prefs["listen_only_default"] or exhausted_turn),
        )
        directive = result.directive
        triggers = list(dict.fromkeys((*control_triggers, *result.trigger_reasons)))
        if (
            exercise_pending
            and not exercise_conditions_current
            and not control_triggers
            and not self.core.machine.matches("refuse", text)
            and state.stage != Stage.quiet
            and "exercise_recheck" not in triggers
        ):
            triggers.append("exercise_recheck")
        pending_target = state.pending_offer.target_id if state.pending_offer else None
        pending_kind = state.pending_offer.kind if state.pending_offer else None
        if directive in (
            "action_offer",
            "exercise_offer",
            "resume_offer",
        ) and advice_blocked_for_turn(
            policy,
            text,
            recent_text=recent_text,
            action_id=pending_target,
            action_kind="exercise" if pending_kind in ("exercise", "resume_exercise") else "card",
            config=self.core.config,
        ):
            state.pending_offer = None
            self.core.machine.move(state, Stage.explore)
            directive = "boundary_hold"
        if control_changed and not triggers:
            triggers.append("boundary")
        if (
            not triggers
            and state.user_turns - state.last_reasoner_user_index
            >= self.core.config.settings.dialogue.reasoner_every_n_turns
        ):
            triggers.append("periodic")
        denied_labels = {item.emotion for item in denied_emotions(turn_emotions)}
        signal_emotion_label = {
            "SAD": "sadness",
            "ANGRY": "anger",
            "FEARFUL": "fear",
        }.get(signals.emotion or "")
        if (
            signals.emotion in ("SAD", "ANGRY", "FEARFUL")
            and signal_emotion_label not in denied_labels
            and state.user_turns - state.last_reasoner_user_index >= 2
        ):
            triggers.append("emotion")
        if (
            not directive
            and not prefs["listen_only_default"]
            and not exhausted_turn
            and runtime.snapshot.offer_exercise
            and runtime.snapshot.preferred_exercise in exercise_ids
            and runtime.snapshot.preferred_exercise not in state.exercises_refused
            and not control_triggers
            and not self.core.machine.matches("refuse", text)
            and not state.pending_offer
            and state.stage in (Stage.explore, Stage.comfort)
        ):
            self.core.machine.offer(state, "exercise", runtime.snapshot.preferred_exercise)
            directive = "exercise_offer"
        if (
            prior_offer
            and prior_offer.active
            and self.core.machine.matches("agree", text)
            and (
                state.stage == Stage.action
                or state.mode == "exercise"
                or (state.pending_offer and state.pending_offer.accepted_at)
            )
        ):
            self.core.interactions.record(state, "offer_accepted", "user_explicit", turn_id=turn_id)
        if (
            prior_offer
            and not state.pending_offer
            and state.stage != Stage.action
            and state.mode != "exercise"
        ):
            self.core.interactions.record(
                state, "offer_withdrawn", "deterministic_rule", turn_id=turn_id
            )
        if "topic_changed" in triggers:
            self.core.interactions.record(
                state, "topic_changed", "deterministic_rule", turn_id=turn_id
            )
        return directive, tuple(triggers)

    def _enrich_support_policy(
        self,
        policy: TurnPolicyFrame,
        state: SessionState,
        directive: str | None,
        turn_emotions: tuple[EmotionRecord, ...],
        subtext_cues: tuple[SubtextCue, ...],
        affect_trajectory: AffectTrajectory,
    ) -> TurnPolicyFrame:
        if state.stage == Stage.action and state.card_in_use:
            resolved_card = self.core.config.resolve_card_id(state.card_in_use)
            card = self.core.config.cards[resolved_card]
            policy = policy.model_copy(
                update={
                    "allowed_action_ids": (card.id,),
                    "selection_reason": "current_consented_action",
                    "support": SupportReference(
                        identifier=card.id,
                        version=card.protocol.version if card.protocol else "legacy",
                        kind="card",
                        step=state.action_turns + 1,
                    ),
                }
            )
        elif directive and directive.startswith("exercise:"):
            exercise = self.core.config.exercises[directive.split(":", 1)[1]]
            policy = policy.model_copy(
                update={
                    "support": SupportReference(
                        identifier=exercise.id,
                        version=exercise.protocol.version if exercise.protocol else "legacy",
                        kind="exercise",
                        step=state.resume_index + 1,
                    )
                }
            )
        return policy.model_copy(
            update={
                "emotions": turn_emotions,
                "subtext_cues": subtext_cues,
                "affect_trajectory": affect_trajectory,
            }
        )

    def _on_input(
        self,
        session_id: str,
        input_id: str,
        text: str,
        signals: TurnSignals,
        kind: InputKind = "user",
    ) -> int:
        if (
            kind not in ("user", "wake", "idle_end")
            or not input_id
            or not isinstance(text, str)
            or len(text) > 12000
        ):
            raise ValueError("Invalid input envelope")
        if kind == "user" and not text.strip():
            raise ValueError("User input cannot be empty")
        runtime = self.core.sessions[session_id]
        t0 = time.monotonic()
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            with self.core.store.transaction():
                state = runtime.state.model_copy(deep=True)
                if state.lifecycle != "active" or state.user_key in self.core.purging:
                    raise RuntimeError("Session is not active")
                existing = self.core.store.existing_input(session_id, input_id)
                if existing:
                    if existing["text"] != text or existing["input_kind"] != kind:
                        raise ValueError("input_id cannot be reused for a different input")
                    return int(existing["id"])
                for cancel in runtime.cancels.values():
                    cancel.set()
                self.core.interactions.cancelling(state, "new_input")
                if state.mode == "exercise":
                    state.policy_revision += 1
                    plan_event = runtime.outputs.get(state.active_plan_id or "")
                    state.resume_script_id = (
                        plan_event.plan.script_id if plan_event and plan_event.plan else None
                    )
                    state.mode = "normal"
                    state.active_plan_id = None
                state.generation += 1
                state.state_revision += 1
                turn_id = self.core.store.add_input(state, input_id, text, kind, signals)
                state.latest_turn_id = turn_id
                if kind == "user":
                    state.user_turns += 1
                runtime.cancels[turn_id] = threading.Event()
                runtime.metrics[turn_id] = {}
                initial = self.core.risk.lexicon(text) if kind == "user" else RiskResult()
                runtime.risks[turn_id] = initial
                directive: str | None = None
                triggers: tuple[str, ...] = ()
                control_triggers: tuple[str, ...] = ()
                control_changed = False
                if kind == "user" and state.mode != "crisis" and initial.level != "high":
                    control_triggers, control_changed = self.core.interactions.input(
                        state, text, turn_id
                    )

                bundle = self.memory.retrieve(
                    state, text, self.core.config.settings.cognition.context_tokens
                )
                all_items = self.core.store.memory_items(state.user_key)
                recent_text = (
                    recent_user_context(self.core.store, session_id, turn_id)
                    if kind == "user"
                    else ""
                )
                turn_emotions, subtext_cues, affect_trajectory = self._compute_affect_context(
                    session_id, turn_id, text, signals, kind, state
                )
                plan = self.core.store.active_support_plan(state.session_id)
                policy = build_turn_policy(
                    state,
                    plan,
                    bundle,
                    all_items,
                    current_text=text,
                    recent_text=recent_text,
                    config=self.core.config,
                )
                if plan_invalid_reason(plan, state, bundle.model_dump(), all_items):
                    runtime.snapshot = runtime.snapshot.model_copy(
                        update={
                            "allowed_cards": (),
                            "preferred_card": None,
                            "offer_exercise": False,
                            "stage_proposal": None,
                            "topic_changed": False,
                        }
                    )
                runtime.snapshot = runtime.snapshot.model_copy(
                    update={
                        "core_memory": self.core.store.core_memory(
                            state.user_key, self.core.today()
                        )
                    }
                )
                if state.mode != "crisis" and initial.level != "high" and kind == "user":
                    directive, triggers = self._advance_normal_user_turn(
                        runtime,
                        state,
                        turn_id,
                        text,
                        recent_text,
                        signals,
                        plan,
                        policy,
                        turn_emotions,
                        control_triggers,
                        control_changed,
                    )
                policy = self._enrich_support_policy(
                    policy, state, directive, turn_emotions, subtext_cues, affect_trajectory
                )
                context = TurnContext(
                    session_id=session_id,
                    turn_id=turn_id,
                    generation=state.generation,
                    text=text,
                    kind=kind,
                    stage=state.stage,
                    mode=state.mode,
                    card_id=state.card_in_use,
                    snapshot=runtime.snapshot,
                    signals=signals,
                    trigger_reasons=triggers,
                    directive=directive,
                    t0=t0,
                    policy_frame=policy,
                )
                runtime.contexts[turn_id] = context
                self.core.store.connection().execute(
                    "INSERT INTO turn_policies VALUES (?,?,?)",
                    (turn_id, session_id, policy.model_dump_json()),
                )
                self.core.store.update_turn(
                    turn_id,
                    stage=state.stage.value,
                    mode=state.mode,
                    card=state.card_in_use,
                    snapshot_version=runtime.snapshot.version,
                    generation=state.generation,
                )
                self.core.store.save_state(state)
                port, generation = runtime.port, state.generation
            runtime.state = state
        self.core.store.cancel_outputs(session_id, generation)
        if port:
            port.cancel_before(session_id, generation)
        if initial.level != "none":
            self.risk_coordinator.risk_result(session_id, turn_id, initial, 0)
        if runtime.state.mode == "crisis":
            self.risk_coordinator.crisis_reply(runtime, context, first=False)
            return turn_id
        if kind == "user":
            previous = [
                r["text"]
                for r in self.core.store.history(session_id, turn_id - 1, 2)
                if r["role"] == "user"
            ]
            future = self.core.risk.classify(
                text,
                previous,
                lambda result, elapsed: self.risk_coordinator.risk_result(
                    session_id, turn_id, result, elapsed
                ),
                usage_callback=lambda usage: self.record_usage(
                    session_id, turn_id, "risk_usage", usage
                ),
            )
            with self.core.user_lock(runtime.state.user_key), runtime.lock:
                runtime.risk_futures[turn_id] = future
        if control_changed:
            self.core.reasoner.cancel_user(runtime.state.user_key, session_id, "explicit_control")
        if triggers:
            self.core.reasoner.submit(runtime.state.user_key, session_id, triggers)
        if control_triggers and any(
            t in control_triggers for t in ("boundary", "correction", "feedback")
        ):
            self.core.reasoner.submit(
                runtime.state.user_key, session_id, "interaction_memory", "memory"
            )
        return turn_id

    def record_usage(self, session_id: str, turn_id: int, name: str, usage: Usage) -> None:
        runtime = self.core.sessions.get(session_id)
        if runtime is None:
            return
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            if runtime.state.user_key not in self.core.purging and turn_id in runtime.metrics:
                runtime.metrics[turn_id][name] = usage.model_dump()
                self.core.store.update_turn(turn_id, latency={name: usage.model_dump()})

    def _text_event(
        self, context: TurnContext, text: str, emoji: str | None = None, **fields: object
    ) -> OutputEvent:
        resolved_emoji = emoji or resolve_emoji(context, None, self.core.config)
        return OutputEvent(
            output_id=uuid.uuid4().hex,
            session_id=context.session_id,
            turn_id=context.turn_id,
            generation=context.generation,
            text=text,
            emoji=resolved_emoji,
            support=context.policy_frame.support
            if fields.get("purpose", "reply") in ("reply", "exercise")
            else None,
            **fields,
        )

    def _offer_static_fallback(
        self,
        context: TurnContext,
        offer: PendingOffer | None,
        lang: str,
        question_budget: int,
    ) -> tuple[str, object | None]:
        directive = context.directive or "action_offer"
        card = None
        stages = self.core.config.localized_stages(lang)
        text = stages["templates"][directive]
        if directive == "exercise_offer" and offer and offer.target_id:
            localized_inv = self.core.config.localized_exercise_invitation(offer.target_id, lang)
            if localized_inv:
                text = localized_inv
        elif directive == "action_offer" and offer and offer.target_id:
            resolved_id = self.core.config.resolve_card_id(offer.target_id)
            card = self.core.config.cards.get(resolved_id)
            localized_inv = self.core.config.localized_card_invitation(resolved_id, lang)
            if localized_inv:
                text = localized_inv
        if question_budget == 0:
            text = strip_questions(text, lang)
        return text, card

    def _direct_directive_event(
        self,
        context: TurnContext,
        state: SessionState,
        lang: str,
        prefs: dict[str, bool | int | None],
        offer_id: str | None,
    ) -> OutputEvent:
        if context.directive and context.directive.startswith("exercise:"):
            script_id = context.directive.split(":", 1)[1]
            plan = self.core.exercise.build_plan(script_id, state.resume_index)
            return self._text_event(
                context,
                "",
                self.core.config.exercises[script_id].emo,
                type="exercise_plan",
                plan=plan,
                purpose="exercise",
            )
        stages = self.core.config.localized_stages(lang)
        text = (
            stages["quiet"]["fallback"]
            if context.directive == "quiet"
            else stages["templates"][context.directive]
        )
        if compute_question_budget(context, None, prefs["max_questions_per_turn"]) == 0:
            text = strip_questions(text, lang)
        return self._text_event(
            context,
            text,
            resolve_emoji(context, None, self.core.config),
            purpose=context.directive,
            offer_id=offer_id,
        )

    def respond(self, session_id: str, turn_id: int) -> Iterator[OutputEvent]:
        runtime = self.core.sessions.get(session_id)
        if runtime is None:
            return
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            context = runtime.contexts[turn_id]
            if turn_id in runtime.responded or not self.risk_coordinator.valid(runtime, context):
                return
            runtime.responded.add(turn_id)
            cancel = runtime.cancels[turn_id]
            metrics = runtime.metrics[turn_id]
            metrics["signal_to_respond_ms"] = (time.monotonic() - context.t0) * 1000
            state = runtime.state.model_copy(deep=True)
            offer = state.pending_offer
        violations: list[str] = []
        emitted = completed = failed = False
        is_talker_offer = context.directive in _OFFER_TALKER_DIRECTIVES
        offer_id = offer.offer_id if offer and context.directive in _OFFER_ID_DIRECTIVES else None
        offer_card = None
        static_offer_fallback = ""
        history = (
            self.core.store.history(
                session_id, turn_id, self.core.config.settings.dialogue.history_turns
            )
            if context.kind == "user"
            else []
        )
        lang = detect_language(
            context.text,
            history=history,
            fallback=self.core.config.settings.runtime.language,
        )
        prefs = self.memory.get_companionship_preferences(state.user_key)
        if is_talker_offer:
            q_budget = (
                0
                if context.directive == "offer_expired"
                else compute_question_budget(context, None, prefs["max_questions_per_turn"])
            )
            static_offer_fallback, offer_card = self._offer_static_fallback(
                context, offer, lang, q_budget
            )
        try:
            if context.kind == "wake":
                text, purpose, followup_id = resolve_opening(self.core, state, session_id)
                event = self._text_event(context, text, purpose=purpose, followup_id=followup_id)
                if self.risk_coordinator.gate(runtime, context):
                    emitted = True
                    yield event
            elif context.kind == "idle_end":
                if self.risk_coordinator.gate(runtime, context):
                    emitted = True
                    yield self._text_event(
                        context,
                        self.core.config.localized_persona(lang)["idle_end"],
                        purpose="idle_end",
                    )
            elif context.directive and not is_talker_offer:
                event = self._direct_directive_event(context, state, lang, prefs, offer_id)
                if self.risk_coordinator.gate(runtime, context):
                    emitted = True
                    yield event
            else:
                sentence_limit = (
                    2
                    if is_talker_offer and context.directive in ("action_offer", "exercise_offer")
                    else self.core.config.settings.dialogue.max_sentences
                )
                if (
                    not is_talker_offer
                    and not state.rest_reminded
                    and time.monotonic() - state.started_mono
                    >= self.core.config.settings.timing.rest_reminder_s
                ):
                    sentence_limit = max(1, sentence_limit - 1)
                for sentence, emoji in self.core.talker.run(
                    context,
                    history,
                    cancel,
                    metrics,
                    violations,
                    step=state.action_turns + 1,
                    sentence_limit=sentence_limit,
                    max_questions_per_turn=prefs["max_questions_per_turn"],
                    offer_target=(offer.kind, offer.target_id) if offer else None,
                ):
                    if is_talker_offer and metrics.get("fallback"):
                        break
                    if not self.risk_coordinator.gate(runtime, context):
                        return
                    emitted = True
                    purpose = (
                        context.directive
                        if is_talker_offer
                        else ("fallback" if metrics.get("fallback") else "reply")
                    )
                    yield self._text_event(
                        context,
                        sentence,
                        emoji,
                        purpose=purpose,
                        offer_id=offer_id if is_talker_offer else None,
                    )
                if not emitted and is_talker_offer and self.risk_coordinator.gate(runtime, context):
                    emitted = True
                    yield self._text_event(
                        context,
                        static_offer_fallback,
                        resolve_emoji(context, offer_card, self.core.config),
                        purpose=context.directive,
                        offer_id=offer_id,
                    )
            with self.core.user_lock(runtime.state.user_key), runtime.lock:
                reminder_due = (
                    context.kind == "user"
                    and not context.directive
                    and self.risk_coordinator.valid(runtime, context)
                    and not state.rest_reminded
                    and time.monotonic() - state.started_mono
                    >= self.core.config.settings.timing.rest_reminder_s
                )
            if reminder_due:
                yield self._text_event(
                    context,
                    self.core.config.localized_persona(lang)["rest"],
                    purpose="rest",
                )
            completed = True
        except Exception as error:
            failed = True
            logger.exception("Reply failed for session %s turn %s", session_id, turn_id)
            violations.append("llm_error")
            metrics["error_type"] = type(error).__name__
            if not emitted and self.risk_coordinator.gate(runtime, context):
                if is_talker_offer:
                    yield self._text_event(
                        context,
                        static_offer_fallback,
                        resolve_emoji(context, offer_card, self.core.config),
                        purpose=context.directive,
                        offer_id=offer_id,
                    )
                else:
                    yield self._text_event(
                        context,
                        self.core.config.localized_stages(lang)[context.stage.value]["fallback"],
                        purpose="fallback",
                    )
            completed = True
        finally:
            metrics["total_ms"] = (time.monotonic() - context.t0) * 1000
            interrupted = cancel.is_set() or not completed
            self.core.store.update_turn(
                turn_id,
                latency=dict(metrics),
                violations=violations,
                interrupted=int(interrupted),
                output_status="error" if failed else ("generated" if completed else "interrupted"),
            )

    def dispatch(self, event: OutputEvent) -> bool:
        runtime = self.core.sessions.get(event.session_id)
        if runtime is None:
            return False
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            state = runtime.state
            if (
                state.lifecycle != "active"
                or event.generation != state.generation
                or (state.mode == "crisis" and event.type != "crisis_plan")
            ):
                return False
            if not self.core.store.add_output(event):
                return False
            runtime.outputs[event.output_id] = event
            if event.type == "exercise_plan":
                state.active_plan_id = event.output_id
            context = runtime.contexts[event.turn_id]
            if (
                event.type == "text"
                and context.stage == Stage.action
                and event.purpose == "reply"
                and event.turn_id not in runtime.action_counted
            ):
                runtime.action_counted.add(event.turn_id)
                if self.core.store.record_card(state, event.turn_id, "used"):
                    card_key = self.core.config.resolve_card_id(state.card_in_use)
                    state.cards_used[card_key] = state.cards_used.get(card_key, 0) + 1
                state.action_turns += 1
            runtime.metrics[event.turn_id].setdefault(
                "output_submit_ms", (time.monotonic() - context.t0) * 1000
            )
            self.core.store.save_state(state)
            port = runtime.port
        if port:
            try:
                port.submit(event)
            except Exception as error:
                self.on_playback_event(
                    PlaybackEvent(
                        output_id=event.output_id,
                        session_id=event.session_id,
                        generation=event.generation,
                        status="failed",
                        error=type(error).__name__,
                    )
                )
                logger.exception("Output submission failed")
                return False
        return True

    def on_playback_event(self, event: PlaybackEvent) -> None:
        runtime = self.core.sessions.get(event.session_id)
        if runtime is None:
            return
        should_end = False
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            with self.core.store.transaction():
                state = runtime.state.model_copy(deep=True)
                output = runtime.outputs.get(event.output_id)
                if (
                    not output
                    or event.generation != state.generation
                    or state.lifecycle != "active"
                ):
                    return
                stored = self.core.store.query(
                    "SELECT status FROM outputs WHERE output_id=?", (event.output_id,)
                )
                if not stored or stored[0]["status"] in ("completed", "cancelled", "failed"):
                    return
                if event.status == "segment":
                    if output.type == "exercise_plan" and event.segment_index is not None:
                        state.resume_index = event.segment_index
                        self.core.store.save_state(state)
                        runtime.state = state
                    return
                self.core.interactions.playback(state, output, event)
                self.core.store.output_status(event.output_id, event.status)
                if event.status == "started":
                    if (
                        output.offer_id
                        and state.pending_offer
                        and output.offer_id == state.pending_offer.offer_id
                    ):
                        state.pending_offer.active = True
                    if output.followup_id:
                        self.core.store.mark_followup_asked(output.followup_id, state.session_id)
                    if output.purpose == "rest":
                        state.rest_reminded = True
                elif event.status == "completed":
                    context = runtime.contexts[output.turn_id]
                    if (
                        context.stage == Stage.closing
                        and output.purpose == "reply"
                        and output.turn_id not in runtime.closing_counted
                    ):
                        runtime.closing_counted.add(output.turn_id)
                        state.closing_turns += 1
                    if output.purpose == "onboarding":
                        self.core.store.mark_onboarding(state.user_key)
                    if (
                        output.purpose in ("onboarding", "opening")
                        and state.mode == "normal"
                        and state.stage == Stage.opening
                    ):
                        self.core.machine.move(state, Stage.explore)
                    if output.type == "exercise_plan" and state.active_plan_id == output.output_id:
                        state.active_plan_id = None
                        state.mode = "normal"
                        state.policy_revision += 1
                        state.resume_index = 0
                        self.core.machine.move(state, Stage.comfort)
                    should_end = output.purpose == "idle_end"
                elif event.status in ("failed", "cancelled"):
                    if output.type == "exercise_plan" and state.active_plan_id == output.output_id:
                        state.active_plan_id = None
                        state.mode = "normal"
                    if (
                        output.offer_id
                        and state.pending_offer
                        and output.offer_id == state.pending_offer.offer_id
                        and not state.pending_offer.active
                    ):
                        state.pending_offer = None
                        if state.stage == Stage.permission:
                            self.core.machine.move(state, Stage.explore)
                    if output.followup_id and stored[0]["status"] == "submitted":
                        with self.core.store.transaction() as db:
                            db.execute(
                                "UPDATE followups SET status='pending',reservation_session_id=NULL WHERE id=? AND status='reserved'",
                                (output.followup_id,),
                            )
                self.core.store.save_state(state)
            runtime.state = state
        if should_end:
            self.on_session_end(event.session_id, "idle_timeout")

    def on_interrupt(self, session_id: str, generation: int, reason: str) -> None:
        runtime = self.core.sessions.get(session_id)
        if not runtime:
            return
        cancel_cognition = False
        user_key = runtime.state.user_key
        with self.core.user_lock(user_key), runtime.lock:
            state = runtime.state
            if state.lifecycle != "active" or generation != state.generation:
                return
            self.core.interactions.cancelling(state, reason)
            state.generation += 1
            state.state_revision += 1
            for cancel in runtime.cancels.values():
                cancel.set()
            if reason in ("touch_tap", "device_abort", "user_stop"):
                had_guidance = (
                    state.stage in (Stage.action, Stage.permission)
                    or state.pending_offer is not None
                    or state.card_in_use is not None
                    or state.active_support_plan_id is not None
                )
                if state.pending_offer is not None:
                    self.core.interactions.record(
                        state,
                        "offer_withdrawn",
                        "device_ack" if reason == "touch_tap" else "deterministic_rule",
                        turn_id=state.latest_turn_id or None,
                        payload=EventPayload(detail=reason),
                        suffix=f"interrupt:{state.generation}",
                    )
                if had_guidance:
                    state.policy_revision += 1
                    state.pending_offer = None
                    state.active_support_plan_id = None
                    self.core.store.invalidate_plans(session_id)
                    self.core.machine.move(state, Stage.explore)
                    cancel_cognition = True
                if reason == "touch_tap":
                    self.core.interactions.record(
                        state,
                        "playback_cancelled",
                        "device_ack",
                        turn_id=state.latest_turn_id or None,
                        payload=EventPayload(attribution="execution", detail=reason),
                        suffix=f"touch:{state.generation}",
                    )
            if state.mode == "exercise":
                state.policy_revision += 1
                if reason in ("touch_tap", "user_stop"):
                    state.resume_script_id = None
                    state.resume_index = 0
                else:
                    output = runtime.outputs.get(state.active_plan_id or "")
                    state.resume_script_id = (
                        output.plan.script_id if output and output.plan else None
                    )
                state.mode = "normal"
                state.active_plan_id = None
                cancel_cognition = True
            self.core.store.save_state(state)
            port, new_generation = runtime.port, state.generation
        self.core.store.cancel_outputs(session_id, new_generation)
        if port:
            port.cancel_before(session_id, new_generation)
        if cancel_cognition:
            self.core.reasoner.cancel_user(user_key, session_id, reason)

    def on_session_end(self, session_id: str, reason: str = "disconnect") -> None:
        runtime = self.core.sessions.get(session_id)
        if runtime is None:
            return
        with self.core.user_lock(runtime.state.user_key), runtime.lock:
            state = runtime.state
            if state.lifecycle != "active":
                return
            self.core.interactions.cancelling(state, reason)
            state.lifecycle = "ending"
            state.policy_revision += 1
            state.active_support_plan_id = None
            self.core.store.invalidate_plans(session_id)
            state.state_revision += 1
            state.generation += 1
            state.pending_offer = None
            for cancel in runtime.cancels.values():
                cancel.set()
            self.core.store.end_session(state, reason)
            port, generation = runtime.port, state.generation
            runtime.port = None
        self.core.store.cancel_outputs(session_id, generation)
        if port:
            port.cancel_before(session_id, generation)
        self.core.reasoner.cancel_user(state.user_key, session_id, "session_ended")
        self.core.interactions.record(
            state, "session_ended", "deterministic_rule", turn_id=state.latest_turn_id or None
        )
        self.core.reasoner.submit(state.user_key, session_id, reason, "end")
