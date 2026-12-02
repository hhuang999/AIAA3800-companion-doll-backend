"""Contextual 5-dimension emotion model distinguishing polarity, subject, time, and basis."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from companion.cognition.base import Contract, EvidenceRef

if TYPE_CHECKING:
    from .models import TurnSignals

EmotionLabel = Literal[
    "worry",
    "sadness",
    "anger",
    "fear",
    "exhaustion",
    "loneliness",
    "relief",
    "neutral",
]
EmotionSubject = Literal["self", "other"]
EmotionPolarity = Literal["affirmed", "denied"]
EmotionTime = Literal["current", "past"]
EmotionBasis = Literal["self_report", "vocal_signal", "inferred"]


class EmotionRecord(Contract):
    """Structured 5-dimension emotion parse bound to a verbatim source quote."""

    emotion: EmotionLabel
    subject: EmotionSubject = "self"
    polarity: EmotionPolarity = "affirmed"
    time: EmotionTime = "current"
    basis: EmotionBasis = "self_report"
    quote: str = Field(default="", max_length=200)
    evidence: tuple[EvidenceRef, ...] = Field(default=(), max_length=2)


_CLAUSE_SPLIT = re.compile(
    r"[。！？!?；;，,\n]+|\.(?!\d)\s*|(?=(?:而是|只是(?![说])|不过|但是|\bbut\b))", re.IGNORECASE
)
_NEGATION_RE = re.compile(
    r"(?:不是|并不|并没有|没那么|没有|没觉得|不算|谈不上|倒不是|"
    r"\b(?:not|never|no longer|hardly|neither)\b|n['’]t\b)",
    re.IGNORECASE,
)
_PAST_RE = re.compile(
    r"(?:昨天|前天|昨晚|上周|上个月|以前|之前|曾经|那时候|过去|"
    r"\b(?:yesterday|last night|last week|last month|earlier|used to|was|were)\b)",
    re.IGNORECASE,
)
_SELF_SUBJ_RE = re.compile(r"(?:我|自己|\b(?:i|i['’]m|i['’]ve|my|me|myself)\b)", re.IGNORECASE)
_OTHER_SUBJ_RE = re.compile(
    r"(?:她|他|他们|她们|朋友|同学|同桌|室友|舍友|老师|班主任|我妈|我爸|妈妈|爸爸|父母|家长|表哥|表姐|别人|"
    r"\b(?:she|he|they|her|his|their|friend|friends|classmate|mom|dad|mother|father|parent|parents|teacher|cousin|someone)\b)",
    re.IGNORECASE,
)

_EMOTION_PATTERNS: tuple[tuple[EmotionLabel, re.Pattern[str]], ...] = (
    (
        "worry",
        re.compile(
            r"(?:紧张|焦虑|担心|发愁|发紧|压力好?大|压力|心慌|睡不着|慌|忐忑|焦躁|"
            r"\b(?:nervous|anxious|worried|worry|worrying|stressed|stress|stressed out|overwhelmed|tense|panicking)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "sadness",
        re.compile(
            r"(?:难过|伤心|委屈|低落|想哭|哭了|沮丧|失落|心碎|"
            r"\b(?:sad|upset|depressed|down|heartbroken|miserable|crying)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "anger",
        re.compile(
            r"(?:生气|愤怒|气死|烦死|恼火|讨厌|憋屈|火大|"
            r"\b(?:angry|mad|furious|annoyed|frustrated|pissed|irritated)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "fear",
        re.compile(
            r"(?:害怕|恐惧|怕|吓坏|不敢|"
            r"\b(?:scared|afraid|terrified|fearful|frightened)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "exhaustion",
        re.compile(
            r"(?:好累|很累|太累|心累|疲惫|倦怠|撑不住|刷不动|学不动|散架|"
            r"\b(?:tired|exhausted|burned out|burnt out|drained|worn out|fatigued)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "loneliness",
        re.compile(
            r"(?:孤独|孤单|没人懂|没人陪|寂寞|一个人|"
            r"\b(?:lonely|alone|isolated)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "relief",
        re.compile(
            r"(?:好多了|轻松|松了口气|开心|高兴|踏实|"
            r"\b(?:relieved|calm|better|happy|glad)\b)",
            re.IGNORECASE,
        ),
    ),
)

_SIGNAL_TO_EMOTION: dict[str, EmotionLabel] = {
    "SAD": "sadness",
    "ANGRY": "anger",
    "FEARFUL": "fear",
    "HAPPY": "relief",
}


def _infer_subject(clause_prefix: str, clause: str) -> EmotionSubject:
    """Resolve who experiences the emotion from the closest subject marker before the cue."""
    self_matches = list(_SELF_SUBJ_RE.finditer(clause_prefix))
    other_matches = list(_OTHER_SUBJ_RE.finditer(clause_prefix))
    if other_matches and not self_matches:
        return "other"
    if other_matches and self_matches:
        return "other" if other_matches[-1].start() > self_matches[-1].start() else "self"
    if _OTHER_SUBJ_RE.search(clause) and not _SELF_SUBJ_RE.search(clause):
        return "other"
    return "self"


def parse_contextual_emotions(
    text: str,
    signals: TurnSignals | None = None,
    turn_id: int | None = None,
) -> tuple[EmotionRecord, ...]:
    """Parse bilingual text and vocal signals into 5D contextual EmotionRecord items."""
    records: list[EmotionRecord] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    evidence = (
        (EvidenceRef(kind="user_turn", id=turn_id, claim="当前语境情绪解析", quote=text[:200]),)
        if turn_id is not None and text.strip()
        else ()
    )

    clauses = [c.strip() for c in _CLAUSE_SPLIT.split(text or "") if c.strip()]
    for clause in clauses:
        clause_time: EmotionTime = "past" if _PAST_RE.search(clause) else "current"
        for emotion, pattern in _EMOTION_PATTERNS:
            match = pattern.search(clause)
            if not match:
                continue
            prefix = clause[: match.start()]
            # Check a bounded local window before the emotion word so an earlier
            # negated clause does not bleed into a contrasted second emotion.
            window = prefix[-28:]
            polarity: EmotionPolarity = "denied" if _NEGATION_RE.search(window) else "affirmed"
            subject = _infer_subject(prefix, clause)
            key = (emotion, subject, polarity, clause_time, "self_report")
            if key in seen:
                continue
            seen.add(key)
            records.append(
                EmotionRecord(
                    emotion=emotion,
                    subject=subject,
                    polarity=polarity,
                    time=clause_time,
                    basis="self_report",
                    quote=clause[:200],
                    evidence=evidence,
                )
            )

    if signals is not None:
        denied_current_self = {
            r.emotion
            for r in records
            if r.subject == "self" and r.polarity == "denied" and r.time == "current"
        }
        affirmed_current_self = {
            r.emotion
            for r in records
            if r.subject == "self" and r.polarity == "affirmed" and r.time == "current"
        }
        vocal_emotions: list[EmotionLabel] = []
        if "Cry" in signals.events:
            vocal_emotions.append("sadness")
        if signals.emotion and signals.emotion in _SIGNAL_TO_EMOTION:
            vocal_emotions.append(_SIGNAL_TO_EMOTION[signals.emotion])
        for vocal in vocal_emotions:
            if vocal in denied_current_self or vocal in affirmed_current_self:
                continue
            key = (vocal, "self", "affirmed", "current", "vocal_signal")
            if key in seen:
                continue
            seen.add(key)
            records.append(
                EmotionRecord(
                    emotion=vocal,
                    subject="self",
                    polarity="affirmed",
                    time="current",
                    basis="vocal_signal",
                    quote=(text or "")[:200],
                    evidence=evidence,
                )
            )
    return tuple(records[:6])


def active_self_emotions(
    records: tuple[EmotionRecord, ...] | list[EmotionRecord],
) -> tuple[EmotionRecord, ...]:
    """Return affirmed, current, self-attributed emotions."""
    return tuple(
        r
        for r in records
        if r.subject == "self" and r.polarity == "affirmed" and r.time == "current"
    )


def denied_emotions(
    records: tuple[EmotionRecord, ...] | list[EmotionRecord],
) -> tuple[EmotionRecord, ...]:
    """Return explicitly denied emotion records."""
    return tuple(r for r in records if r.polarity == "denied")


def emotion_prompt_projection(
    records: tuple[EmotionRecord, ...] | list[EmotionRecord],
) -> list[dict]:
    """Compact JSON-serializable projection of contextual emotions for Talker."""
    return [
        {
            "emotion": r.emotion,
            "subject": r.subject,
            "polarity": r.polarity,
            "time": r.time,
            "basis": r.basis,
            "quote": r.quote,
        }
        for r in records
    ]
