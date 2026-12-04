"""Deterministic consent and dialogue transitions."""

from __future__ import annotations

import re
import time
import uuid

from .config import Config
from .models import PendingOffer, RuleResult, SessionState, Snapshot, Stage, TurnSignals
from .nlu import is_action_relief_wrapup, matches_transition

Q_TRANSITIONS = {
    (Stage.explore, Stage.comfort),
    (Stage.comfort, Stage.permission),
    (Stage.action, Stage.closing),
    (Stage.comfort, Stage.explore),
    (Stage.permission, Stage.explore),
    (Stage.action, Stage.explore),
    (Stage.closing, Stage.explore),
}


class StateMachine:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.rules = {
            name: tuple(re.compile(p) for p in patterns)
            for name, patterns in config.rules["transitions"].items()
        }

    def matches(self, name: str, text: str) -> bool:
        return matches_transition(name, text, self.rules)

    @staticmethod
    def can_reasoner_transition(current: Stage, target: Stage) -> bool:
        return (current, target) in Q_TRANSITIONS

    @staticmethod
    def move(state: SessionState, target: Stage) -> None:
        if state.stage != target:
            if state.stage in (Stage.action, Stage.quiet) or target in (Stage.action, Stage.quiet):
                state.policy_revision += 1
            state.stage = target
            state.state_revision += 1
            if target == Stage.closing:
                state.closing_turns = 0
        if target != Stage.action:
            state.card_in_use = None
            state.action_id = None
            state.action_turns = 0

    def offer(self, state: SessionState, kind: str, target: str | None = None) -> None:
        state.pending_offer = PendingOffer(
            offer_id=uuid.uuid4().hex,
            kind=kind,
            target_id=target,
            topic_revision=state.topic_revision,
            offered_turn_id=state.latest_turn_id,
            offered_user_index=state.user_turns,
        )
        if kind == "action":
            state.permission_asked_topic = state.topic_revision

    def eligible(self, state: SessionState, snapshot: Snapshot) -> list[str]:
        if snapshot.assessment.seeker_state.emotion_intensity == "high":
            return []
        result = []
        for raw_id in snapshot.allowed_cards:
            identifier = self.config.resolve_card_id(raw_id)
            card = self.config.cards.get(identifier)
            if (
                card
                and card.status != "draft"
                and (
                    card.status != "enabled"
                    or self.config.content_reviewed(f"cards/{card.id}.yaml")
                )
                and card.id not in state.cards_refused
                and raw_id not in state.cards_refused
                and state.cards_used.get(card.id, 0) < card.limits["per_session"]
                and snapshot.assessment.seeker_state.emotion_intensity
                not in card.constraints.get("excluded_emotion_intensities", [])
                and snapshot.assessment.seeker_state.readiness
                not in card.constraints.get("excluded_readiness", [])
                and card.id not in result
            ):
                result.append(card.id)
        return result

    def _can_offer_exercise(
        self, state: SessionState, snapshot: Snapshot, allowed_exercise_ids: tuple[str, ...]
    ) -> str | None:
        exercise_id = snapshot.preferred_exercise
        if (
            snapshot.offer_exercise
            and exercise_id in allowed_exercise_ids
            and exercise_id in self.config.exercises
            and exercise_id not in state.exercises_refused
        ):
            return exercise_id
        return None

    def _try_offer_from_snapshot(
        self,
        state: SessionState,
        snapshot: Snapshot,
        allowed_exercise_ids: tuple[str, ...],
        *,
        prefer_exercise: bool,
        fired_rule: str,
        triggers: list[str],
        enter_action_if_card: bool = False,
    ) -> RuleResult:
        if prefer_exercise:
            exercise_id = self._can_offer_exercise(state, snapshot, allowed_exercise_ids)
            if exercise_id is not None:
                if enter_action_if_card:
                    # A generic request for help is not consent to a particular exercise.
                    self.offer(state, "exercise", exercise_id)
                    return RuleResult(directive="exercise_offer")
                self.move(state, Stage.permission)
                self.offer(state, "exercise", exercise_id)
                return RuleResult(
                    fired_rules=(fired_rule,),
                    trigger_reasons=tuple(triggers),
                    directive="exercise_offer",
                )
        cards = self.eligible(state, snapshot)
        preferred = self.config.resolve_card_id(snapshot.preferred_card)
        selected = preferred if preferred in cards else (cards[0] if cards else None)
        if enter_action_if_card:
            if selected is not None:
                self.move(state, Stage.action)
                state.card_in_use = selected
                state.action_id = uuid.uuid4().hex
                state.pending_offer = None
                return RuleResult(fired_rules=("R2",), trigger_reasons=tuple(triggers))
            return RuleResult(
                trigger_reasons=(*triggers, "missing_card"),
                directive="waiting_card",
            )
        self.move(state, Stage.permission)
        self.offer(state, "action", selected)
        return RuleResult(
            fired_rules=(fired_rule,),
            trigger_reasons=tuple(triggers),
            directive="action_offer",
        )

    def _handle_active_offer(
        self,
        state: SessionState,
        offer: PendingOffer,
        text: str,
        snapshot: Snapshot,
        now: float,
        allowed_exercise_ids: tuple[str, ...],
        *,
        refusal: bool,
        crying: bool,
        correction: bool,
        triggers: list[str],
    ) -> RuleResult:
        settings = self.config.settings.dialogue
        expired = offer.topic_revision != state.topic_revision
        if offer.kind in ("exercise", "resume_exercise"):
            expired |= offer.target_id not in allowed_exercise_ids
        if offer.accepted_at is not None:
            expired |= now - offer.accepted_at >= settings.accepted_wait_s
            expired |= state.user_turns - offer.accepted_user_index > settings.accepted_wait_turns
        else:
            expired |= state.user_turns - offer.offered_user_index > settings.offer_valid_turns
        if offer.kind == "action" and (
            crying or correction or snapshot.assessment.seeker_state.emotion_intensity == "high"
        ):
            expired = True
        if refusal or expired:
            if refusal and offer.target_id and offer.kind == "action":
                state.cards_refused.add(offer.target_id)
            if refusal and offer.target_id and offer.kind in ("exercise", "resume_exercise"):
                state.exercises_refused.add(offer.target_id)
            state.pending_offer = None
            self.move(state, Stage.explore)
            return RuleResult(
                fired_rules=("R3",), trigger_reasons=tuple(triggers), directive="offer_expired"
            )
        if not offer.active:
            return RuleResult(trigger_reasons=tuple(triggers), directive=None)
        if self.matches("agree", text):
            if offer.kind in ("exercise", "resume_exercise"):
                state.mode = "exercise"
                state.policy_revision += 1
                state.pending_offer = None
                return RuleResult(
                    fired_rules=("exercise_accepted",), directive=f"exercise:{offer.target_id}"
                )
            offer.accepted_at = now
            offer.accepted_user_index = state.user_turns
            offer.status = "accepted_waiting_card"
        if offer.status == "accepted_waiting_card":
            return self._try_offer_from_snapshot(
                state,
                snapshot,
                allowed_exercise_ids,
                prefer_exercise=True,
                fired_rule="R2",
                triggers=triggers,
                enter_action_if_card=True,
            )
        state.pending_offer = None
        self.move(state, Stage.explore)
        return RuleResult(
            fired_rules=("offer_yielded",), trigger_reasons=tuple(triggers), directive=None
        )

    def _handle_post_offer_controls(
        self,
        state: SessionState,
        text: str,
        snapshot: Snapshot,
        allowed_exercise_ids: tuple[str, ...],
        exercise_conditions_current: bool,
        *,
        refusal: bool,
        crying: bool,
        correction: bool,
        triggers: list[str],
    ) -> RuleResult | None:
        settings = self.config.settings.dialogue
        card = self.config.cards.get(self.config.resolve_card_id(state.card_in_use))
        action_limit = (
            min(settings.max_action_turns, len(card.talker.steps))
            if card
            else settings.max_action_turns
        )
        if state.stage == Stage.action and (
            state.action_turns >= action_limit
            or (
                state.action_turns >= 1
                and is_action_relief_wrapup(text)
                and not refusal
                and not correction
            )
        ):
            self.move(state, Stage.closing)
            return RuleResult(fired_rules=("R8",), trigger_reasons=tuple(triggers))
        if state.stage == Stage.closing and state.closing_turns >= 2:
            self.move(state, Stage.quiet)
            return RuleResult(fired_rules=("closing_limit",), directive="quiet")
        exercise_ask = self.matches("exercise_ask", text)
        if (
            (self.matches("ask", text) or exercise_ask)
            and not refusal
            and state.stage in (Stage.explore, Stage.comfort, Stage.quiet, Stage.opening)
        ):
            return self._try_offer_from_snapshot(
                state,
                snapshot,
                allowed_exercise_ids,
                prefer_exercise=exercise_ask,
                fired_rule="R1",
                triggers=[*triggers, "ask_for_help"],
            )
        if crying and not refusal:
            # Crying requests reassessment; it does not establish that body focus is suitable.
            self.move(state, Stage.comfort)
            return RuleResult(trigger_reasons=tuple(triggers))
        if state.resume_script_id and not refusal and not correction:
            if state.resume_script_id not in allowed_exercise_ids:
                if exercise_conditions_current:
                    state.resume_script_id = None
                    state.resume_index = 0
                    return RuleResult(directive="offer_expired")
                return RuleResult(
                    trigger_reasons=(*triggers, "exercise_recheck"),
                    directive="waiting_card",
                )
            self.offer(state, "resume_exercise", state.resume_script_id)
            state.resume_script_id = None
            return RuleResult(directive="resume_offer")
        return None

    def apply_rules(
        self,
        state: SessionState,
        text: str,
        signals: TurnSignals,
        snapshot: Snapshot,
        now: float | None = None,
        *,
        allowed_exercise_ids: tuple[str, ...] = (),
        exercise_conditions_current: bool = False,
        listen_only_default: bool = False,
    ) -> RuleResult:
        now = time.monotonic() if now is None else now
        refusal = self.matches("refuse", text)
        correction = self.matches("correct", text)
        triggers = ["correction"] if correction else []
        crying = "Cry" in signals.events
        if crying:
            triggers.append("cry")
        if refusal:
            triggers.append("refusal")
        if self.matches("quiet", text):
            state.pending_offer = None
            state.resume_script_id = None
            state.resume_index = 0
            self.move(state, Stage.quiet)
            return RuleResult(
                fired_rules=("R4",), trigger_reasons=tuple(triggers), directive="quiet"
            )
        if self.matches("change_topic", text):
            state.topic_revision += 1
            state.pending_offer = None
            state.resume_script_id = None
            state.resume_index = 0
            self.move(state, Stage.explore)
            return RuleResult(fired_rules=("topic_changed",), trigger_reasons=("topic_changed",))
        if refusal and state.resume_script_id:
            state.exercises_refused.add(state.resume_script_id)
            state.resume_script_id = None
            state.resume_index = 0
        if state.stage == Stage.action and (crying or refusal or correction):
            if refusal and state.card_in_use:
                state.cards_refused.add(state.card_in_use)
            state.pending_offer = None
            self.move(state, Stage.explore)
            return RuleResult(fired_rules=("R6",), trigger_reasons=tuple(triggers))
        if (
            snapshot.version > state.applied_snapshot_version
            and snapshot.topic_changed
            and snapshot.stage_proposal
            and snapshot.stage_proposal.to == Stage.explore
            and self.can_reasoner_transition(state.stage, Stage.explore)
        ):
            state.applied_snapshot_version = snapshot.version
            state.topic_revision += 1
            state.pending_offer = None
            self.move(state, Stage.explore)
            return RuleResult(fired_rules=("Q4",), trigger_reasons=("topic_changed",))
        if state.pending_offer:
            return self._handle_active_offer(
                state,
                state.pending_offer,
                text,
                snapshot,
                now,
                allowed_exercise_ids,
                refusal=refusal,
                crying=crying,
                correction=correction,
                triggers=triggers,
            )
        post_result = self._handle_post_offer_controls(
            state,
            text,
            snapshot,
            allowed_exercise_ids,
            exercise_conditions_current,
            refusal=refusal,
            crying=crying,
            correction=correction,
            triggers=triggers,
        )
        if post_result is not None:
            return post_result
        if state.stage == Stage.quiet:
            if len(text.strip()) >= 15 and not refusal:
                self.move(state, Stage.explore)
                return RuleResult(fired_rules=("R5",), trigger_reasons=tuple(triggers))
            return RuleResult(trigger_reasons=tuple(triggers), directive="quiet")
        if snapshot.version > state.applied_snapshot_version:
            state.applied_snapshot_version = snapshot.version
            proposal = snapshot.stage_proposal
            if (
                proposal
                and not (refusal or correction)
                and self.can_reasoner_transition(state.stage, proposal.to)
            ):
                if proposal.to == Stage.permission:
                    if (
                        not listen_only_default
                        and snapshot.assessment.seeker_state.emotion_intensity != "high"
                        and state.permission_asked_topic != state.topic_revision
                    ):
                        return self._try_offer_from_snapshot(
                            state,
                            snapshot,
                            allowed_exercise_ids,
                            prefer_exercise=True,
                            fired_rule="Q2",
                            triggers=triggers,
                        )
                else:
                    self.move(state, proposal.to)
                    return RuleResult(fired_rules=("Q",), trigger_reasons=tuple(triggers))
        if state.stage == Stage.opening:
            self.move(state, Stage.explore)
        return RuleResult(trigger_reasons=tuple(triggers))
