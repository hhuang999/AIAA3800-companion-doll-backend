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
SubtextCue = Literal[
    "ironic_minimization",
    "rest_guilt",
    "burden_withdrawal",
    "mixed_affect",
]
AffectTrajectory = Literal["initial", "escalating", "stuck", "relieving"]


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


_NEGATIVE_EMOTIONS: frozenset[EmotionLabel] = frozenset(
    {"worry", "sadness", "anger", "fear", "exhaustion", "loneliness"}
)
_IRONIC_DIRECT_RE = re.compile(
    r"(?:反正(?:都|也)?(?:那样|习惯|没用|无所谓)|习惯(?:了|考砸|失败)|早(?:就)?麻了|随便吧|无所谓了|都这样了|"
    r"\b(?:used\s+to\s+failing|doesn['’]?t\s+(?:even\s+)?matter(?:\s+anymore)?|"
    r"(?:i['’]?m|it['’]?s)\s+(?:fine|ok|okay)\s*,\s*whatever|\bwhatever\b(?![^.,!?]{0,12}\byou\b)|"
    r"numb\s+to\s+it|nothing\s+matters(?:\s+anymore)?)\b)",
    re.IGNORECASE,
)
_SURFACE_FINE_RE = re.compile(
    r"(?:没事|还好|还行|我很好|挺好的?|"
    r"\b(?:i['’]?m\s+(?:fine|ok|okay|alright)|it['’]?s\s+(?:fine|ok|okay)|all\s+good)\b)",
    re.IGNORECASE,
)
_FAILURE_SELF_DEP_RE = re.compile(
    r"(?:考砸|不及格|失败|没用|好笨|太蠢|废物|丢人|拖后腿|比不上|不如别人|真差劲|"
    r"\b(?:fail(?:ed|ing)?|useless|stupid|worthless|pathetic|loser|screwed\s+up|messed\s+up|let\s+(?:them|everyone)\s+down)\b)",
    re.IGNORECASE,
)
_REST_GUILT_RE = re.compile(
    r"(?:(?:歇|休息|躺|躺下|停下|睡|玩|放松|喘口气).{0,14}(?:犯罪|心虚|内疚|愧疚|罪恶感|偷懒|不配|愧对)|"
    r"不(?:刷题|学习|学|写作业|背书|卷).{0,10}(?:心虚|内疚|愧疚|罪恶感|像犯罪|慌|焦虑)|"
    r"\b(?:resting|rest|taking\s+a\s+break|slowing\s+down|relaxing|doing\s+nothing)\b.{0,24}"
    r"\b(?:crime|guilty|guilt|shame|lazy|wrong|undeserved)\b|"
    r"\bguilty\s+(?:for|about)\s+(?:resting|taking\s+a\s+break|relaxing|stopping|sleeping)\b|"
    r"\bcan['’]?t\s+(?:even\s+)?rest\s+without\s+guilt\b)",
    re.IGNORECASE,
)
_BURDEN_WITHDRAWAL_RE = re.compile(
    r"(?:(?:不想|别|不要|怕|免得).{0,6}(?:添麻烦|麻烦你|烦你|拖累|耽误你|给你添堵)|"
    r"(?:说了|讲了)(?:也|都)?没用|(?:不配|不值得)被(?:关心|听)|别管我了|我自己扛着?吧|"
    r"\b(?:don['’]?t\s+want\s+to\s+be\s+a\s+burden|be\s+a\s+burden|burdening\s+(?:you|anyone|people)|"
    r"sorry\s+(?:for|to)\s+(?:bother|bothering|trouble|troubling)\s+you|wasting\s+your\s+time|"
    r"no\s+point\s+(?:talking|saying\s+anything)|shouldn['’]?t\s+bother\s+you)\b)",
    re.IGNORECASE,
)
_GUILT_CUE_RE = re.compile(
    r"(?:对不起|愧疚|内疚|自责|亏欠|\b(?:guilty|guilt|ashamed|feel\s+bad\s+for)\b)",
    re.IGNORECASE,
)
_ANGER_PATTERN = next(pattern for label, pattern in _EMOTION_PATTERNS if label == "anger")


def _has_self_anger(text: str, records: tuple[EmotionRecord, ...]) -> bool:
    for record in records:
        if record.emotion != "anger" or record.polarity != "affirmed" or record.time != "current":
            continue
        if record.subject == "self":
            return True
        match = _ANGER_PATTERN.search(record.quote)
        if match and not _OTHER_SUBJ_RE.search(record.quote[: match.start()]):
            return True
    return False


def parse_subtext_cues(
    text: str,
    records: tuple[EmotionRecord, ...],
    signals: TurnSignals | None = None,
) -> tuple[SubtextCue, ...]:
    """Detect implicit affective subtext cues from bilingual text, parsed records, and vocal signals."""
    body = text or ""
    cues: list[SubtextCue] = []
    active = active_self_emotions(records)
    active_emotions = {r.emotion for r in active if r.emotion != "neutral"}
    vocal_distress = signals is not None and (signals.emotion == "SAD" or "Cry" in signals.events)
    has_neg_self = bool(active_emotions & _NEGATIVE_EMOTIONS)

    if _IRONIC_DIRECT_RE.search(body) or (
        _SURFACE_FINE_RE.search(body)
        and (_FAILURE_SELF_DEP_RE.search(body) or vocal_distress or has_neg_self)
    ):
        cues.append("ironic_minimization")

    if _REST_GUILT_RE.search(body):
        cues.append("rest_guilt")

    if _BURDEN_WITHDRAWAL_RE.search(body):
        cues.append("burden_withdrawal")

    if len(active_emotions) >= 2 or (
        _has_self_anger(body, records) and (_GUILT_CUE_RE.search(body) or "rest_guilt" in cues)
    ):
        cues.append("mixed_affect")

    return tuple(cues)


def compute_affect_trajectory(
    prior_emotions: list[tuple[EmotionRecord, ...]],
    current_records: tuple[EmotionRecord, ...],
    subtext_cues: tuple[SubtextCue, ...],
    signals: TurnSignals | None = None,
) -> AffectTrajectory:
    """Classify turn-over-turn emotional progression as initial, escalating, stuck, or relieving."""
    if not prior_emotions:
        return "initial"

    curr_active = active_self_emotions(current_records)
    curr_neg = {r.emotion for r in curr_active if r.emotion in _NEGATIVE_EMOTIONS}
    curr_relief = any(r.emotion == "relief" for r in curr_active)
    curr_denied_neg = {
        r.emotion
        for r in denied_emotions(current_records)
        if r.subject == "self" and r.time == "current" and r.emotion in _NEGATIVE_EMOTIONS
    }

    prior_neg_sets = [
        {r.emotion for r in active_self_emotions(turn) if r.emotion in _NEGATIVE_EMOTIONS}
        for turn in prior_emotions
    ]
    last_neg = prior_neg_sets[-1]
    any_prior_neg = any(prior_neg_sets)
    crying = signals is not None and "Cry" in signals.events
    severe_subtext = bool(subtext_cues)

    if (
        curr_relief
        and not crying
        and not severe_subtext
        and (not curr_neg or len(curr_neg) < len(last_neg))
    ):
        return "relieving"
    if any_prior_neg and not curr_neg and curr_denied_neg and not crying and not severe_subtext:
        return "relieving"

    if crying and (curr_neg or severe_subtext or not curr_relief):
        return "escalating"
    if any_prior_neg and not curr_neg and severe_subtext:
        return "escalating"
    if curr_neg:
        if last_neg and len(curr_neg) > len(last_neg):
            return "escalating"
        if not last_neg and (len(curr_neg) >= 2 or severe_subtext):
            return "escalating"
        if last_neg and (
            "burden_withdrawal" in subtext_cues or "ironic_minimization" in subtext_cues
        ):
            return "escalating"
        if any_prior_neg:
            return "stuck"

    return "initial"
