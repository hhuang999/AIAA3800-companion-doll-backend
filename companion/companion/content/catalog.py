"""Filter before ranking: semantic relevance never grants permission."""

import re

from companion.core.emotion import active_self_emotions

from .models import SelectionDecision, StrategySelection

_EN_CARD_KEYWORDS: dict[str, tuple[str, ...]] = {
    "comparison_reframe": (
        "rank",
        "ranking",
        "leaderboard",
        "falling behind",
        "compare",
        "comparison",
        "classmate",
        "peer",
        "peers",
    ),
    "concrete_step": (
        "overthink",
        "overthinking",
        "rumination",
        "stuck",
        "homework",
        "assignment",
        "mistake",
        "problem",
        "start",
    ),
    "exam_steadying": (
        "exam",
        "test",
        "mock exam",
        "tomorrow",
        "nervous",
        "sweaty",
        "blank",
        "countdown",
        "panic",
    ),
    "expectation_boundary": (
        "parent",
        "mom",
        "dad",
        "family",
        "nagging",
        "expectation",
        "relative",
        "pressure",
    ),
    "kind_self_talk": (
        "fail",
        "failure",
        "worthless",
        "useless",
        "perfect",
        "self-blame",
        "not good enough",
        "mess up",
    ),
    "safe_communication": (
        "fight",
        "argument",
        "misunderstanding",
        "explain",
        "roommate",
        "communicate",
        "talk to",
        "speak up",
    ),
    "safe_support": (
        "lonely",
        "alone",
        "ashamed",
        "burden",
        "afraid to tell",
        "who can help",
        "reach out",
        "support",
        "unsafe",
    ),
    "values_exploration": (
        "major",
        "track",
        "college",
        "future",
        "lost",
        "meaning",
        "career",
        "direction",
        "choice",
    ),
    "worry_parking": (
        "can't sleep",
        "insomnia",
        "bedtime",
        "sleep",
        "stay up",
        "late night",
        "lying awake",
        "night",
    ),
}

_EN_EXERCISE_PHRASES: dict[str, tuple[str, ...]] = {
    "bedtime": (
        "bedtime exercise",
        "bedtime pause",
        "sleep exercise",
        "wind-down exercise",
        "wind down exercise",
    ),
    "breathing_60s": (
        "breathing exercise",
        "breath exercise",
        "breathing pause",
    ),
    "grounding": (
        "grounding exercise",
        "grounding pause",
        "look around exercise",
    ),
}


class StrategyCatalog:
    def __init__(self, config):
        self.config = config

    def _resolve_support_feedback(self, support_feedback) -> dict[tuple[str, str], str]:
        resolve = getattr(self.config, "resolve_card_id", None)
        latest: dict[tuple[str, str], tuple[tuple[int, object], str]] = {}
        for item in support_feedback or ():
            if (
                getattr(item, "status", "active") != "active"
                or getattr(item, "kind", None) != "support_experience"
                or item.support is None
                or item.feedback_valence not in ("positive", "negative")
            ):
                continue
            identifier = (
                resolve(item.support.identifier)
                if resolve and item.support.kind == "card"
                else item.support.identifier
            )
            key = (item.support.kind, identifier)
            order = (item.source_cursor, item.recorded_at)
            previous = latest.get(key)
            if previous is None or order >= previous[0]:
                latest[key] = (order, item.feedback_valence)
        return {key: valence for key, (_, valence) in latest.items()}

    def select(
        self, assessment, state, text: str, *, limit: int = 3, support_feedback=()
    ) -> StrategySelection:
        decisions = []
        pressure, pathways = set(assessment.pressure_types), set(assessment.pathway_signals)
        feedback = self._resolve_support_feedback(support_feedback)
        exhausted = any(
            r.emotion == "exhaustion"
            for r in active_self_emotions(getattr(assessment, "emotion_records", ()))
        )
        lowered = text.lower()
        for card in self.config.cards.values():
            reasons = []
            protocol = card.protocol
            valence = feedback.get(("card", card.id))
            if card.status == "draft":
                reasons.append("draft")
            if card.status == "enabled" and not self.config.content_reviewed(
                f"cards/{card.id}.yaml"
            ):
                reasons.append("content_not_checked")
            if card.id in state.cards_refused:
                reasons.append("refused_this_session")
            if valence == "negative":
                reasons.append("prior_negative_feedback")
            if state.cards_used.get(card.id, 0) >= card.limits["per_session"]:
                reasons.append("session_limit")
            if assessment.emotion_intensity in card.constraints.get(
                "excluded_emotion_intensities", []
            ):
                reasons.append("emotion_excluded")
            if assessment.readiness in card.constraints.get("excluded_readiness", []) or (
                exhausted and assessment.expressed_need != "solve"
            ):
                reasons.append("readiness_excluded")
            if assessment.expressed_need in ("listen", "quiet"):
                reasons.append("current_need_has_no_action")
            excluded_contexts = set(protocol.excluded_contexts) if protocol else set()
            if card.id != "safe_support":
                excluded_contexts.add("unsafe_relationship")
            if excluded_contexts.intersection(assessment.support_constraints):
                reasons.append("context_excluded")
            if protocol and not set(protocol.required_contexts) <= set(
                assessment.support_constraints
            ):
                reasons.append("missing_required_context")
            matched = pressure.intersection(card.targets.pressure_types)
            matched_paths = pathways.intersection(card.targets.pathways)
            if (card.targets.pressure_types or card.targets.pathways) and not (
                matched or matched_paths
            ):
                reasons.append("no_target_match")
            # Lexical ties are only ranked after all business exclusions.
            score = len(matched) * 2 + len(matched_paths) * 3
            if protocol:
                en_hits = sum(
                    bool(re.search(rf"\b{re.escape(word)}", lowered))
                    for word in _EN_CARD_KEYWORDS.get(card.id, ())
                )
                zh_hits = sum(word in text for word in protocol.keywords)
                score += min(3, zh_hits + en_hits)
            if valence == "positive":
                score += 4
            decisions.append(
                SelectionDecision(
                    strategy_id=card.id,
                    version=protocol.version if protocol else "legacy-fixture",
                    eligible=not reasons,
                    reasons=tuple(reasons) or ("target_and_constraints_matched",),
                    score=score,
                )
            )
        ranked = sorted(
            (d for d in decisions if d.eligible), key=lambda d: (-d.score, d.strategy_id)
        )
        return StrategySelection(
            catalog_version=self.config.content.version if self.config.content else "legacy",
            selected_ids=tuple(d.strategy_id for d in ranked[:limit]),
            decisions=tuple(decisions),
        )

    def project(self, selection: StrategySelection) -> list[dict]:
        result = []
        for identifier in selection.selected_ids:
            card = self.config.cards[identifier]
            value = {
                "id": card.id,
                "name": card.name,
                "when": card.reasoner.when_any,
                "not_when": card.reasoner.not_when,
            }
            if card.protocol:
                value["protocol"] = card.protocol.model_dump(
                    include={
                        "version",
                        "mechanism",
                        "evidence_ids",
                        "required_contexts",
                        "excluded_contexts",
                    }
                )
            result.append(value)
        return result

    def exercises(self, assessment, state, text="", *, support_feedback=()) -> list[dict]:
        """Only project eligible, reviewed exercises; consent remains a Core decision."""
        if assessment.expressed_need in ("listen", "quiet") or state.mode == "crisis":
            return []
        feedback = self._resolve_support_feedback(support_feedback)
        contexts = set(assessment.support_constraints)
        lowered = text.lower()
        requested = {
            exercise.id
            for exercise in self.config.exercises.values()
            if exercise.protocol
            and (
                any(phrase in text for phrase in exercise.protocol.request_phrases)
                or any(phrase in lowered for phrase in _EN_EXERCISE_PHRASES.get(exercise.id, ()))
            )
        }
        result = []
        for exercise in self.config.exercises.values():
            protocol = exercise.protocol
            if (
                exercise.status == "draft"
                or (requested and exercise.id not in requested)
                or protocol is None
                or exercise.id in state.exercises_refused
                or feedback.get(("exercise", exercise.id)) == "negative"
                or not self.config.content_reviewed(f"exercises/{exercise.id}.yaml")
                or not set(protocol.required_contexts) <= contexts
                or set(protocol.excluded_contexts) & contexts
                or (
                    protocol.pathways
                    and not set(protocol.pathways) & set(assessment.pathway_signals)
                )
            ):
                continue
            result.append(
                {
                    "id": exercise.id,
                    "name": exercise.name,
                    **protocol.model_dump(
                        include={
                            "version",
                            "goal",
                            "evidence_ids",
                            "prerequisites",
                            "required_contexts",
                            "excluded_contexts",
                        }
                    ),
                }
            )
        result.sort(
            key=lambda item: -(1 if feedback.get(("exercise", item["id"])) == "positive" else 0)
        )
        return result
