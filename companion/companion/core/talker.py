"""Stream plain speech immediately with early first-clause dispatch and safe rail recovery."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterator

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from companion.cognition.models import Usage
from companion.cognition.policy import boundary_blocks_probe, prompt_projection
from companion.llm.client import LLMClient
from companion.memory.service import estimate_tokens

from .config import Card, Config
from .emotion import active_self_emotions
from .helpers import resolve_emoji
from .i18n import (
    ENGLISH_CARD_SUMMARIES,
    ENGLISH_EXERCISE_GOALS,
    ENGLISH_EXERCISE_NAMES,
)
from .models import Stage, TurnContext
from .nlu import detect_language, is_zero_question_cue
from .output_rail import OutputRail

SEVERE_RAILS = {"rail_medical", "rail_appearance", "rail_intimate", "rail_guarantee"}
DANGLING_PREFIX = re.compile(
    r"^(?:这|那|它|他|她|所以|而且|但是|不过|然后|因为|或者|这样|那样|因此|再|也|还|"
    r"(?:so|but|and|or|then|because|however|therefore|thus|moreover|furthermore|besides|also|yet|this|that|it)\b)",
    re.IGNORECASE,
)


def _content_chars(text: str) -> int:
    return sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or ch.isalnum())


def strip_questions(text: str, lang: str) -> str:
    """Replace question marks with localized sentence stops when question budget is zero."""
    if "?" not in text and "？" not in text:
        return text
    replacement = "." if lang == "en" else "。"
    cleaned = re.sub(r"[?？]+", replacement, text)
    if lang == "en":
        return re.sub(r"\.{2,}", ".", cleaned)
    return re.sub(r"。{2,}", "。", cleaned)


def compute_question_budget(
    context: TurnContext, card: Card | None, max_questions_per_turn: int | None
) -> int:
    """Allow 1 natural question unless explicitly blocked by user, stage, boundary, or exhaustion."""
    user_asked = any(mark in context.text for mark in ("?", "？"))
    heavy_exhaustion_rest = (
        any(r.emotion == "exhaustion" for r in active_self_emotions(context.policy_frame.emotions))
        and not user_asked
        and context.stage != Stage.permission
        and card is None
    )
    if (
        max_questions_per_turn == 0
        or context.directive == "offer_expired"
        or context.stage.value == "quiet"
        or context.policy_frame.objective in ("quiet", "quiet_presence", "low_energy_companionship")
        or any(
            a.kind == "no_topic_probe" and a.target in (None, "current_topic")
            for a in context.policy_frame.avoid
        )
        or any(
            boundary_blocks_probe(b, None, context.text)
            or (b.boundary_rule == "no_advice" and is_zero_question_cue(b.value))
            for b in context.policy_frame.active_boundaries
        )
        or is_zero_question_cue(context.text)
        or heavy_exhaustion_rest
    ):
        return 0
    return 1


def _build_offer_intent(
    config: Config,
    context: TurnContext,
    lang: str,
    offer_target: tuple[str, str | None] | None,
) -> tuple[dict[str, str] | None, Card | None]:
    if context.directive not in ("action_offer", "exercise_offer"):
        return None, None
    target_id = offer_target[1] if offer_target else None
    templates = config.localized_stages(lang)["templates"]
    if context.directive == "exercise_offer":
        ex_id = target_id or context.snapshot.preferred_exercise
        exercise = config.exercises.get(ex_id) if ex_id else None
        if exercise is not None:
            name = (
                ENGLISH_EXERCISE_NAMES.get(exercise.id, exercise.name)
                if lang == "en"
                else exercise.name
            )
            invitation = (
                config.localized_exercise_invitation(exercise.id, lang)
                or templates["exercise_offer"]
            )
            mechanism = (
                ENGLISH_EXERCISE_GOALS.get(
                    exercise.id, exercise.protocol.goal if exercise.protocol else ""
                )
                if lang == "en"
                else (exercise.protocol.goal if exercise.protocol else "")
            )
            return {
                "kind": "exercise",
                "id": exercise.id,
                "name": name,
                "invitation": invitation,
                "mechanism": mechanism,
            }, None
        return {
            "kind": "exercise",
            "id": "",
            "name": "",
            "invitation": templates["exercise_offer"],
            "mechanism": "",
        }, None

    raw_card = target_id or context.snapshot.preferred_card
    resolved_id = config.resolve_card_id(raw_card) if raw_card else None
    target_card = config.cards.get(resolved_id) if resolved_id else None
    if target_card is not None:
        summary = ENGLISH_CARD_SUMMARIES.get(target_card.id, {}) if lang == "en" else {}
        name = str(summary.get("name", target_card.name))
        invitation = (
            config.localized_card_invitation(target_card.id, lang) or templates["action_offer"]
        )
        mechanism = str(
            summary.get(
                "mechanism",
                target_card.protocol.mechanism if target_card.protocol else "",
            )
        )
        return {
            "kind": "card",
            "id": target_card.id,
            "name": name,
            "invitation": invitation,
            "mechanism": mechanism,
        }, target_card
    return {
        "kind": "card",
        "id": "",
        "name": "",
        "invitation": templates["action_offer"],
        "mechanism": "",
    }, None


class Talker:
    def __init__(self, config: Config, llm: LLMClient) -> None:
        self.config = config
        self.llm = llm
        self.rail = OutputRail(config)
        self.env = Environment(
            loader=FileSystemLoader(config.directory / "prompts"),
            undefined=StrictUndefined,
            autoescape=False,
        )

    def parse_tag(self, line: str, context: TurnContext, violations: list[str]) -> str:
        match = re.fullmatch(
            r"<<state=([^;]+);card=([^;]+);emo=([^;]+);offer=([^>]+)>>", line.strip()
        )
        if not match:
            violations.append("missing_tag")
            return self.config.rules["emojis"]["default"]
        stage, card, emoji, offer = match.groups()
        if stage != context.stage.value:
            violations.append("tag_state_mismatch")
        if card != (context.card_id or "-"):
            violations.append("card_not_allowed")
        if offer != "-":
            # Invitations are gated by StateMachine directives rather than the tag offer field.
            violations.append("offer_not_allowed")
        if emoji not in self.config.rules["emojis"]["allowed"]:
            violations.append("emoji_not_allowed")
            return self.config.rules["emojis"]["default"]
        return emoji

    @staticmethod
    def _next_boundary(buffer: str, *, allow_clause: bool) -> tuple[int | None, bool]:
        strong = set("。！？!?；\n")
        clauses = set("，,：:")
        closing = set('”’」』"')
        in_quote = False
        chars = 0
        for i, char in enumerate(buffer):
            if char == '"':
                in_quote = not in_quote
            elif char in ("“", "「", "『"):
                in_quote = True
            elif char in ("”", "」", "』"):
                in_quote = False
            if "\u4e00" <= char <= "\u9fff" or char.isalnum():
                chars += 1
            is_period = (
                char == "."
                and chars >= 2
                and i + 1 < len(buffer)
                and (buffer[i + 1].isspace() or buffer[i + 1] in closing)
                and not (i >= 1 and buffer[i - 1].isdigit() and buffer[i + 1].isdigit())
                and not (
                    i >= 1 and buffer[i - 1].isalpha() and (i < 2 or not buffer[i - 2].isalpha())
                )
            )
            if ((char in strong or is_period) and chars >= 2) or (char == "…" and chars >= 8):
                end = i + 1
                while end < len(buffer) and buffer[end] in closing:
                    end += 1
                if not in_quote:
                    return end, False
                if end > i + 1 or char == "\n" or chars >= 45:
                    return end, False
            if (
                allow_clause
                and not in_quote
                and char in clauses
                and chars >= 8
                and not (
                    char == ":"
                    and i >= 1
                    and buffer[i - 1].isdigit()
                    and (i + 1 >= len(buffer) or buffer[i + 1].isdigit())
                )
            ):
                return i + 1, True
        return None, False

    def _prepare_messages(
        self,
        context: TurnContext,
        history: list[dict],
        step: int,
        max_questions_per_turn: int | None,
        offer_target: tuple[str, str | None] | None,
    ) -> tuple[list[dict], Card | None, Card | None, dict, int]:
        config = self.config
        card_id = config.resolve_card_id(context.card_id)
        card = config.cards.get(card_id)
        lang = detect_language(
            context.text,
            history=history,
            fallback=config.settings.runtime.language,
        )
        question_budget = compute_question_budget(context, card, max_questions_per_turn)
        offer_intent, offer_card = _build_offer_intent(config, context, lang, offer_target)
        render_persona = config.localized_persona(lang)
        render_rules = config.localized_rules(lang)
        render_stage = config.localized_stages(lang)[context.stage.value]
        render_card = card
        if card is not None and lang == "en" and card.id in ENGLISH_CARD_SUMMARIES:
            summary = ENGLISH_CARD_SUMMARIES[card.id]
            render_card = card.model_copy(
                update={
                    "name": str(summary["name"]),
                    "talker": card.talker.model_copy(update={"steps": list(summary["steps"])}),
                    "protocol": card.protocol.model_copy(
                        update={"mechanism": str(summary["mechanism"])}
                    )
                    if card.protocol
                    else None,
                }
            )
        action_step = (
            render_card.talker.steps[min(step, len(render_card.talker.steps)) - 1]
            if render_card
            else None
        )
        policy_json = prompt_projection(
            context.policy_frame, config.settings.cognition.context_tokens
        )
        prompt = self.env.get_template("talker.j2").render(
            persona=render_persona,
            rules=render_rules,
            context=context,
            stage=render_stage,
            card=render_card,
            step=step,
            action_step=action_step,
            signals=context.signals.model_dump_json(),
            question_budget=question_budget,
            lang=lang,
            directive=context.directive,
            offer_intent=offer_intent,
        )
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": "<policy_data>" + policy_json + "</policy_data>"},
        ]
        for row in history:
            messages.append({"role": row["role"], "content": row["text"]})
        if not history or history[-1].get("id") != context.turn_id:
            messages.append({"role": "user", "content": context.text})
        return messages, card, offer_card, render_stage, question_budget

    def _consume_header(
        self,
        header: str,
        context: TurnContext,
        emoji: str,
        violations: list[str],
    ) -> tuple[bool, bool, str, str]:
        stripped = header.lstrip()
        if stripped and not stripped.startswith("<"):
            return True, False, header, emoji
        if "\n" in header:
            line, rest = header.split("\n", 1)
            parsed_emoji = self.parse_tag(line, context, violations)
            if line.startswith("<<") and parsed_emoji in self.config.rules["emojis"]["allowed"]:
                emoji = parsed_emoji
            elif not line.startswith("<<"):
                rest = line + "\n" + rest
            return True, False, rest, emoji
        if len(header) > 256:
            violations.append("missing_tag")
            return True, header.startswith("<<"), "" if header.startswith("<<") else header, emoji
        return False, False, "", emoji

    def run(
        self,
        context: TurnContext,
        history: list[dict],
        cancel: threading.Event,
        metrics: dict,
        violations: list[str],
        step: int = 1,
        sentence_limit: int | None = None,
        max_questions_per_turn: int | None = None,
        offer_target: tuple[str, str | None] | None = None,
    ) -> Iterator[tuple[str, str]]:
        config = self.config
        effective_limit = sentence_limit or config.settings.dialogue.max_sentences
        messages, card, offer_card, render_stage, question_budget = self._prepare_messages(
            context, history, step, max_questions_per_turn, offer_target
        )
        metrics["talker_usage"] = Usage(
            input_tokens=estimate_tokens(messages), source="estimated"
        ).model_dump()

        stream = self.llm.stream_chat(
            config.settings.llm.talker_model,
            messages,
            cancel,
            context.t0 + config.settings.timing.talker_total_timeout_s,
            first_token_timeout_s=config.settings.timing.talker_first_token_timeout_ms / 1000,
            temperature=0.7,
            max_tokens=160,
            usage_callback=lambda value: metrics.__setitem__("talker_usage", value.model_dump()),
        )
        header = buffer = ""
        parsed = discard_header = early_clause_used = dropped_previous = severe_abort = False
        emoji = resolve_emoji(context, card or offer_card, config)
        count = questions = 0
        forbidden = tuple(card.talker.never_say) if card else ()

        def check_sentence(segment: str) -> tuple[str, ...]:
            rejected = self.rail.check(segment, context.stage, forbidden)
            if questions + sum(segment.count(mark) for mark in ("?", "？")) > question_budget:
                rejected += ("rail_questions",)
            return rejected

        try:
            for token in stream:
                if cancel.is_set():
                    return
                metrics.setdefault("first_token_ms", (time.monotonic() - context.t0) * 1000)
                if discard_header:
                    if "\n" not in token:
                        continue
                    _, token = token.split("\n", 1)
                    discard_header = False
                if not parsed:
                    header += token
                    parsed, discard_header, buffer, emoji = self._consume_header(
                        header, context, emoji, violations
                    )
                    if not parsed:
                        continue
                else:
                    buffer += token
                if count:
                    buffer = buffer.lstrip(" \n")
                while True:
                    allow_clause = count == 0 and not early_clause_used and not dropped_previous
                    boundary, is_clause = self._next_boundary(buffer, allow_clause=allow_clause)
                    if boundary is None:
                        break
                    sentence, buffer = buffer[:boundary].strip(), buffer[boundary:]
                    if not sentence:
                        continue
                    if dropped_previous and DANGLING_PREFIX.match(sentence):
                        violations.append("rail_orphan_fragment")
                        continue
                    rejected = check_sentence(sentence)
                    if rejected:
                        violations.extend(rejected)
                        dropped_previous = True
                        if count == 0 and set(rejected) & SEVERE_RAILS:
                            severe_abort = True
                            break
                        continue
                    dropped_previous = False
                    if is_clause:
                        early_clause_used = True
                        effective_limit = min(3, effective_limit + 1)
                    if cancel.is_set():
                        return
                    metrics.setdefault("first_sentence_ms", (time.monotonic() - context.t0) * 1000)
                    questions += sum(sentence.count(mark) for mark in ("?", "？"))
                    count += 1
                    yield sentence, emoji
                    if count >= effective_limit:
                        if _content_chars(buffer) > 0:
                            violations.append("too_many_sentences")
                        return
                if severe_abort:
                    break
            if not parsed and not severe_abort:
                if header.startswith("<<"):
                    violations.append("malformed_tag")
                buffer = "" if header.startswith("<<") else header
            tail = buffer.strip()
            if (
                not severe_abort
                and _content_chars(tail) > 0
                and count < effective_limit
                and not cancel.is_set()
            ):
                if dropped_previous and DANGLING_PREFIX.match(tail):
                    violations.append("rail_orphan_fragment")
                else:
                    rejected = check_sentence(tail)
                    if rejected:
                        violations.extend(rejected)
                    else:
                        count += 1
                        metrics.setdefault(
                            "first_sentence_ms", (time.monotonic() - context.t0) * 1000
                        )
                        yield tail, emoji
            if count == 0 and not cancel.is_set():
                metrics["fallback"] = True
                yield render_stage["fallback"], emoji
        finally:
            close = getattr(stream, "close", None)
            if close:
                close()
