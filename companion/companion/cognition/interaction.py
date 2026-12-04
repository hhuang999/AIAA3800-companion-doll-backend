"""Immediate explicit controls and attributable execution/user events."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING

from companion.core.models import OutputEvent, PlaybackEvent, SessionState, Stage
from companion.core.nlu import (
    detect_correction_cues,
    detect_feedback_signal,
    detect_preference_updates,
    extract_nickname,
    mentions_nickname,
)
from companion.memory.concepts import targets_overlap
from companion.memory.models import MemoryCandidate

from .base import EvidenceRef
from .models import EventPayload, InteractionEvent

if TYPE_CHECKING:
    from companion.core.api import CompanionCore
    from companion.memory.service import MemoryService


class Interactions:
    def __init__(self, core: CompanionCore, memory: MemoryService) -> None:
        self.core, self.store, self.memory = core, core.store, memory

    def record(
        self,
        state: SessionState,
        event_type: str,
        origin: str,
        *,
        turn_id: int | None = None,
        output: OutputEvent | None = None,
        payload: EventPayload | None = None,
        evidence: tuple[EvidenceRef, ...] = (),
        suffix: str = "",
    ) -> InteractionEvent:
        support_plan_id = state.active_support_plan_id
        if output:
            policies = self.store.query(
                "SELECT data FROM turn_policies WHERE turn_id=?", (output.turn_id,)
            )
            if policies:
                support_plan_id = json.loads(policies[0]["data"]).get("effective_support_plan_id")
        payload = payload or EventPayload()
        if output and output.support:
            payload = payload.model_copy(update={"support": output.support})
        event = InteractionEvent(
            event_id=uuid.uuid4().hex,
            idempotency_key=f"{state.session_id}:{turn_id}:{output.output_id if output else ''}:{event_type}:{suffix}",
            user_key=state.user_key,
            session_id=state.session_id,
            turn_id=turn_id,
            output_id=output.output_id if output else None,
            offer_id=output.offer_id
            if output
            else state.pending_offer.offer_id
            if state.pending_offer
            else None,
            support_plan_id=support_plan_id,
            event_type=event_type,
            origin=origin,
            payload=payload,
            evidence=evidence,
        )
        if self.store.record_interaction(event):
            return event
        return InteractionEvent.model_validate_json(
            self.store.query(
                "SELECT data FROM interaction_events WHERE idempotency_key=?",
                (event.idempotency_key,),
            )[0]["data"]
        )

    def _handle_correction(
        self,
        state: SessionState,
        text: str,
        turn_id: int,
        evidence: tuple[EvidenceRef, ...],
        *,
        factual_cue: bool,
    ) -> None:
        self.record(
            state,
            "user_correction",
            "user_explicit",
            turn_id=turn_id,
            evidence=evidence,
            payload=EventPayload(text=text[:500]),
        )
        nickname_cue = mentions_nickname(text)
        # Only explicit factual corrections invalidate matching recalled memories;
        # dialogue clarifications trigger re-analysis without deleting unrelated memories.
        if not (factual_cue or nickname_cue):
            return
        recent_recalled: set[str] = set()
        if factual_cue and not nickname_cue:
            prev_policies = self.store.query(
                "SELECT data FROM turn_policies WHERE session_id=? AND turn_id<? ORDER BY turn_id DESC LIMIT 1",
                (state.session_id, turn_id),
            )
            if prev_policies:
                proj = json.loads(prev_policies[0]["data"]).get("memory_projection", {})
                recent_recalled = {
                    m["memory_id"] for m in proj.get("items", ()) if "memory_id" in m
                }
        with self.store.transaction() as db:
            invalidated_any = False
            for item in self.store.memory_items(state.user_key, db):
                if item.kind not in ("fact_preference", "episodic_event"):
                    continue
                matches_item = (
                    item.value in text
                    or item.key in text
                    or targets_overlap(item.value, text)
                    or (nickname_cue and item.key == "nickname")
                    or (item.memory_id in recent_recalled and factual_cue)
                )
                if matches_item:
                    invalidated_any = True
                    self.store.set_memory_status(db, item, "invalidated")
                    db.execute(
                        "INSERT INTO memory_corrections VALUES (?,?,?,?) ON CONFLICT(user_key,kind,key) DO UPDATE SET source_turn_id=MAX(memory_corrections.source_turn_id,excluded.source_turn_id)",
                        (state.user_key, item.kind, item.key, turn_id),
                    )
            if invalidated_any:
                db.execute(
                    "UPDATE user_revisions SET memory_revision=memory_revision+1 WHERE user_key=?",
                    (state.user_key,),
                )

    def _handle_feedback(
        self,
        state: SessionState,
        text: str,
        turn_id: int,
        evidence: tuple[EvidenceRef, ...],
        *,
        feedback_valence: str,
        explicit_feedback: bool,
    ) -> bool:
        outputs = self.store.query(
            "SELECT data FROM outputs WHERE session_id=? AND status IN ('started','completed') AND turn_id<? ORDER BY created_at DESC LIMIT 2",
            (state.session_id, turn_id),
        )
        target = json.loads(outputs[0]["data"]) if explicit_feedback and outputs else None
        output = OutputEvent.model_validate(target) if target else None
        payload = EventPayload(
            text=text[:500],
            attribution="explicit" if output else "unattributed",
            valence=feedback_valence,
        )
        event = self.record(
            state,
            "explicit_feedback",
            "user_explicit",
            turn_id=turn_id,
            output=output,
            payload=payload,
            evidence=evidence,
        )
        if not output:
            return False
        if feedback_valence == "negative" and output.support:
            if output.support.kind == "card":
                state.cards_refused.add(output.support.identifier)
            else:
                state.exercises_refused.add(output.support.identifier)
        candidate = MemoryCandidate(
            kind="support_experience",
            key="feedback:" + output.output_id,
            value=text[:500],
            source_refs=(
                *evidence,
                EvidenceRef(
                    kind="interaction_event",
                    id=event.event_id,
                    claim="明确反馈与原输出关联",
                ),
            ),
            scope="persistent",
            mention_policy="only_when_raised",
            support=output.support,
            feedback_valence=payload.valence,
        )
        self.memory.commit((candidate,), state, turn_id)
        return True

    def input(self, state: SessionState, text: str, turn_id: int) -> tuple[tuple[str, ...], bool]:
        triggers: list[str] = []
        machine = self.core.machine
        evidence = (
            EvidenceRef(kind="user_turn", id=turn_id, claim="当前用户明确表达", quote=text[:300]),
        )
        boundary = self.memory.explicit_boundary(text, state, turn_id)
        pref_updates = detect_preference_updates(text)
        factual_cue, clarification_cue = detect_correction_cues(text)
        correction = machine.matches("correct", text) or factual_cue or clarification_cue
        refusal = machine.matches("refuse", text)
        feedback_valence, explicit_feedback = detect_feedback_signal(text)
        if pref_updates:
            self.memory.set_companionship_preferences(
                state.user_key, source_turn_id=turn_id, **pref_updates
            )
            self.record(
                state,
                "boundary_requested",
                "user_explicit",
                turn_id=turn_id,
                evidence=evidence,
                payload=EventPayload(
                    text=text[:500],
                    target="companionship_preferences",
                    scope="persistent",
                    detail=json.dumps(pref_updates, ensure_ascii=False, separators=(",", ":")),
                ),
                suffix="preferences",
            )
            triggers.append("preference")
        if boundary:
            self.memory.commit((boundary,), state, turn_id)
            self.record(
                state,
                "boundary_requested",
                "user_explicit",
                turn_id=turn_id,
                evidence=evidence,
                payload=EventPayload(text=text[:500], target=boundary.target, scope=boundary.scope),
            )
            triggers.append("boundary")
        if correction:
            self._handle_correction(state, text, turn_id, evidence, factual_cue=factual_cue)
            triggers.append("correction")
        if refusal:
            refused_card = state.card_in_use or (
                state.pending_offer.target_id if state.pending_offer else None
            )
            if refused_card in self.core.config.cards:
                state.cards_refused.add(refused_card)
            if refused_card in self.core.config.exercises:
                state.exercises_refused.add(refused_card)
            self.record(
                state,
                "support_refused",
                "user_explicit",
                turn_id=turn_id,
                evidence=evidence,
                payload=EventPayload(text=text[:500], action_id=refused_card, valence="negative"),
            )
            triggers.append("refusal")
        if feedback_valence is not None and self._handle_feedback(
            state,
            text,
            turn_id,
            evidence,
            feedback_valence=feedback_valence,
            explicit_feedback=explicit_feedback,
        ):
            triggers.append("feedback")
        if self.repeated_failure(state):
            triggers.append("repeated_failure")
        nickname = extract_nickname(text)
        if nickname:
            self.memory.commit(
                (
                    MemoryCandidate(
                        kind="fact_preference",
                        key="nickname",
                        value=nickname,
                        source_refs=evidence,
                        scope="persistent",
                        mention_policy="allowed",
                    ),
                ),
                state,
                turn_id,
            )
        control = (
            bool(triggers)
            or machine.matches("quiet", text)
            or machine.matches("change_topic", text)
        )
        if control:
            state.policy_revision += 1
            state.active_support_plan_id = None
            self.store.invalidate_plans(state.session_id)
            restrictive_pref = (
                pref_updates.get("listen_only_default") is True
                or pref_updates.get("max_questions_per_turn") == 0
            )
            if boundary or correction or feedback_valence == "negative" or restrictive_pref:
                state.pending_offer = None
                state.resume_script_id = None
                if state.stage in (Stage.action, Stage.permission):
                    machine.move(state, Stage.explore)
        return tuple(triggers), control

    def repeated_failure(self, state: SessionState) -> bool:
        """Two explicit failures on the same attributable target in four user turns."""
        rows = self.store.query(
            "SELECT data FROM interaction_events WHERE session_id=? AND turn_id IN "
            "(SELECT id FROM turns WHERE session_id=? AND role='user' ORDER BY id DESC LIMIT 4) "
            "AND event_type IN ('support_refused','user_correction','explicit_feedback')",
            (state.session_id, state.session_id),
        )
        failures: dict[str, set[int]] = {}
        for row in rows:
            event = json.loads(row["data"])
            if event["event_type"] == "explicit_feedback" and (
                event["payload"]["attribution"] != "explicit"
                or event["payload"]["valence"] != "negative"
            ):
                continue
            target = event["offer_id"] or event["support_plan_id"]
            if target:
                failures.setdefault(target, set()).add(event["turn_id"])
        return any(len(turns) >= 2 for turns in failures.values())

    def playback(self, state: SessionState, output: OutputEvent, event: PlaybackEvent) -> None:
        self.record(
            state,
            "playback_" + event.status,
            "server_playback",
            turn_id=output.turn_id,
            output=output,
            payload=EventPayload(attribution="execution", detail=event.error),
        )
        if output.type == "exercise_plan" and event.status in ("completed", "cancelled"):
            self.record(
                state,
                "exercise_completed" if event.status == "completed" else "exercise_interrupted",
                "server_playback",
                turn_id=output.turn_id,
                output=output,
                payload=EventPayload(
                    attribution="execution",
                    detail="server estimate; no device ACK or benefit inference",
                ),
            )

    def cancelling(self, state: SessionState, reason: str) -> None:
        for row in self.store.query(
            "SELECT data FROM outputs WHERE session_id=? AND status IN ('submitted','started')",
            (state.session_id,),
        ):
            output = OutputEvent.model_validate_json(row["data"])
            self.record(
                state,
                "playback_cancelled",
                "deterministic_rule",
                turn_id=output.turn_id,
                output=output,
                payload=EventPayload(attribution="execution", detail=reason),
            )
            if output.type == "exercise_plan":
                self.record(
                    state,
                    "exercise_interrupted",
                    "deterministic_rule",
                    turn_id=output.turn_id,
                    output=output,
                    payload=EventPayload(attribution="execution", detail=reason),
                )
