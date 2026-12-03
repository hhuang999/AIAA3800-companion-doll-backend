"""Deterministic consent and dialogue transitions."""

import re
import time
import uuid

from .config import Config
from .models import PendingOffer, RuleResult, SessionState, Snapshot, Stage, TurnSignals

Q_TRANSITIONS = {
    (Stage.explore, Stage.comfort),
    (Stage.comfort, Stage.permission),
    (Stage.action, Stage.closing),
    (Stage.comfort, Stage.explore),
    (Stage.permission, Stage.explore),
    (Stage.action, Stage.explore),
    (Stage.closing, Stage.explore),
}


EN_TRANSITIONS = {
    "ask": (
        re.compile(
            r"\b(?:what should i do|how (?:do|can) i (?:handle|deal|cope)|any (?:advice|tips)|"
            r"help me figure out|can you help me with)\b",
            re.IGNORECASE,
        ),
    ),
    "agree": (
        re.compile(
            r"^(?!.*\b(?:no|not|don['’]?t|stop|never|tired|wait)\b)"
            r"(?:yes|yeah|yep|sure|okay|ok|sounds good|let['’]?s try|go ahead)[\s.,!]*$",
            re.IGNORECASE,
        ),
    ),
    "refuse": (
        re.compile(
            r"\b(?:no (?:study )?tips|no advice|don['’]?t give(?: me)?(?: any)? (?:study )?(?:tips|advice)|"
            r"just listen|not now|no thanks|don['’]?t want (?:tips|advice)|stop coaching)\b",
            re.IGNORECASE,
        ),
        re.compile(r"\bnot that i (?:do not|don['’]?t) want to\b", re.IGNORECASE),
        re.compile(
            r"^(?:yes|yeah|yep|sure|okay|ok)\b[^.!?]{0,40}\b(?:but|actually|though)\b[^.!?]{0,40}\b"
            r"(?:not|don['’]?t|no|tired|later|skip)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:rather not|maybe later|not right now|skip (?:it|that|this)|"
            r"don['’]?t feel up to (?:it|that)|don['’]?t want to try)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:不是|倒不是)不(?:想|愿意)[^。！？!?]{0,16}(?:只是|就是|太累|好累|没力气|算了)"
        ),
    ),
    "quiet": (
        re.compile(
            r"\b(?:stop asking|leave me alone|too tired to talk|be quiet|stop talking|"
            r"that['’]?s enough for tonight)\b",
            re.IGNORECASE,
        ),
    ),
    "correct": (
        re.compile(
            r"\b(?:that['’]?s not what i meant|you got (?:it|that|my name) wrong|"
            r"call me [A-Za-z][\w-]{0,15}\s*,?\s*not)\b",
            re.IGNORECASE,
        ),
    ),
    "change_topic": (
        re.compile(
            r"\b(?:change the (?:topic|subject)|talk about something else|never mind)\b",
            re.IGNORECASE,
        ),
    ),
}


class StateMachine:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.rules = {
            name: tuple(re.compile(p) for p in patterns)
            for name, patterns in config.rules["transitions"].items()
        }

    def matches(self, name: str, text: str) -> bool:
        stripped = text.strip()
        if name == "agree" and (
            any(p.search(stripped) for p in self.rules["refuse"])
            or any(p.search(stripped) for p in EN_TRANSITIONS["refuse"])
        ):
            return False
        return any(pattern.search(stripped) for pattern in self.rules[name]) or any(
            pattern.search(stripped) for pattern in EN_TRANSITIONS.get(name, ())
        )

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
        settings = self.config.settings.dialogue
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
        offer = state.pending_offer
        if offer:
            expired = offer.topic_revision != state.topic_revision
            if offer.kind in ("exercise", "resume_exercise"):
                expired |= offer.target_id not in allowed_exercise_ids
            if offer.accepted_at is not None:
                expired |= now - offer.accepted_at >= settings.accepted_wait_s
                expired |= (
                    state.user_turns - offer.accepted_user_index > settings.accepted_wait_turns
                )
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
            if offer.active and self.matches("agree", text):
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
                exercise_id = snapshot.preferred_exercise
                if (
                    snapshot.offer_exercise
                    and exercise_id in allowed_exercise_ids
                    and exercise_id in self.config.exercises
                    and exercise_id not in state.exercises_refused
                ):
                    # A generic request for help is not consent to a particular exercise.
                    self.offer(state, "exercise", exercise_id)
                    return RuleResult(directive="exercise_offer")
                cards = self.eligible(state, snapshot)
                if cards:
                    preferred = self.config.resolve_card_id(snapshot.preferred_card)
                    selected = preferred if preferred in cards else cards[0]
                    self.move(state, Stage.action)
                    state.card_in_use = selected
                    state.action_id = uuid.uuid4().hex
                    state.pending_offer = None
                    return RuleResult(fired_rules=("R2",), trigger_reasons=tuple(triggers))
                return RuleResult(
                    trigger_reasons=tuple(triggers + ["missing_card"]), directive="waiting_card"
                )
            return RuleResult(trigger_reasons=tuple(triggers), directive="clarify_offer")
        card = self.config.cards.get(self.config.resolve_card_id(state.card_in_use))
        action_limit = (
            min(settings.max_action_turns, len(card.talker.steps))
            if card
            else settings.max_action_turns
        )
        if state.stage == Stage.action and state.action_turns >= action_limit:
            self.move(state, Stage.closing)
            return RuleResult(fired_rules=("R8",), trigger_reasons=tuple(triggers))
        if state.stage == Stage.closing and state.closing_turns >= 2:
            self.move(state, Stage.quiet)
            return RuleResult(fired_rules=("closing_limit",), directive="quiet")
        exercise_ask = bool(
            re.search(
                r"(?:想|要|可以).*(?:做|试).{0,8}练习|"
                r"\b(?:want to|try|do)\b.{0,16}\b(?:breathing|grounding|bedtime|relax(?:ation)?)\s+exercise\b",
                text,
                re.IGNORECASE,
            )
        )
        if (
            (self.matches("ask", text) or exercise_ask)
            and not refusal
            and state.stage in (Stage.explore, Stage.comfort, Stage.quiet, Stage.opening)
        ):
            exercise_id = snapshot.preferred_exercise
            if (
                exercise_ask
                and snapshot.offer_exercise
                and exercise_id in allowed_exercise_ids
                and exercise_id in self.config.exercises
                and exercise_id not in state.exercises_refused
            ):
                self.move(state, Stage.permission)
                self.offer(state, "exercise", exercise_id)
                return RuleResult(
                    fired_rules=("R1",),
                    trigger_reasons=tuple(triggers + ["ask_for_help"]),
                    directive="exercise_offer",
                )
            cards = self.eligible(state, snapshot)
            preferred = self.config.resolve_card_id(snapshot.preferred_card)
            selected = preferred if preferred in cards else cards[0] if cards else None
            self.move(state, Stage.permission)
            self.offer(state, "action", selected)
            return RuleResult(
                fired_rules=("R1",),
                trigger_reasons=tuple(triggers + ["ask_for_help"]),
                directive="action_offer",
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
                    trigger_reasons=tuple(triggers + ["exercise_recheck"]),
                    directive="waiting_card",
                )
            self.offer(state, "resume_exercise", state.resume_script_id)
            state.resume_script_id = None
            return RuleResult(directive="resume_offer")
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
                        exercise_id = snapshot.preferred_exercise
                        if (
                            snapshot.offer_exercise
                            and exercise_id in allowed_exercise_ids
                            and exercise_id in self.config.exercises
                            and exercise_id not in state.exercises_refused
                        ):
                            self.move(state, Stage.permission)
                            self.offer(state, "exercise", exercise_id)
                            return RuleResult(
                                fired_rules=("Q2",),
                                trigger_reasons=tuple(triggers),
                                directive="exercise_offer",
                            )
                        cards = self.eligible(state, snapshot)
                        preferred = self.config.resolve_card_id(snapshot.preferred_card)
                        selected = preferred if preferred in cards else cards[0] if cards else None
                        self.move(state, Stage.permission)
                        self.offer(state, "action", selected)
                        return RuleResult(
                            fired_rules=("Q2",),
                            trigger_reasons=tuple(triggers),
                            directive="action_offer",
                        )
                else:
                    self.move(state, proposal.to)
                    return RuleResult(fired_rules=("Q",), trigger_reasons=tuple(triggers))
        if state.stage == Stage.opening:
            self.move(state, Stage.explore)
        return RuleResult(trigger_reasons=tuple(triggers))
