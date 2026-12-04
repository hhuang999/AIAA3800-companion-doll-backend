"""Unified bilingual NLU helpers for language, transitions, boundaries, and cues."""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml

from companion.cognition.base import EvidenceRef
from companion.memory.models import MemoryCandidate

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_ALPHA_RE = re.compile(r"[A-Za-z]")


@lru_cache(maxsize=1)
def _default_rules_transitions() -> dict[str, tuple[re.Pattern[str], ...]]:
    rules_path = Path(__file__).parents[1] / "config" / "rules.yaml"
    data = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    return {
        name: tuple(re.compile(pattern) for pattern in patterns)
        for name, patterns in data["transitions"].items()
    }


EN_TRANSITIONS: dict[str, tuple[re.Pattern[str], ...]] = {
    "ask": (
        re.compile(
            r"\b(?:what should i do|how (?:do|can) i (?:handle|deal|cope)|any (?:advice|tips)|"
            r"help me figure out|can you help me with)\b",
            re.IGNORECASE,
        ),
    ),
    "agree": (
        re.compile(
            r"^(?:yes|yeah|yep|yup|sure|okay|ok|alright|sounds good|let['’]?s try(?: that| it)?|go ahead)"
            r"(?:[\s,]+(?:please|thing|tell me(?: what to try| how)?|"
            r"let['’]?s(?: do that| try(?: that| it)?| go ahead| start| break it down)?|"
            r"help me(?: break it down| figure it out| try)?|what['’]?s the first step|do that|i['’]?m in|why not))*"
            r"[\s.,!?]*$",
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

_EXERCISE_ASK_RE = re.compile(
    r"(?:想|要|可以).*(?:做|试).{0,8}练习|"
    r"\b(?:want to|try|do)\b.{0,16}\b(?:breathing|grounding|bedtime|relax(?:ation)?)\s+exercise\b",
    re.IGNORECASE,
)
_AGREE_BLOCK_RE = re.compile(
    r"(?:难受|好累|太累|很累|心累|好烦|好痛|好怕|好慌|好焦虑|好紧张|好难过|好委屈|想哭|"
    r"算了|不用|不要|不想|不愿|不行|不可以|没用|没力气|做不到|别问|别提|别给|不是|但是|不过|只是太)|"
    r"\b(?:no|not|never|don['’]?t|do\s+not|can['’]?t|cannot|won['’]?t|stop|skip|later|"
    r"tired|exhausted|hurt|pain|awful|terrible|wait|but|however|except|unless)\b",
    re.IGNORECASE,
)

_RESET_ALL_PREF_RE = re.compile(
    r"(?:重置|清空|恢复默认)(?:所有)?(?:陪伴)?偏好|"
    r"\breset\s+(?:all\s+)?companionship\s+preferences\b",
    re.IGNORECASE,
)
_RESET_LISTEN_PREF_RE = re.compile(
    r"(?:取消|关闭|撤销|重置)(?:默认)?只(?:听我说|倾听)(?:模式)?|"
    r"取消只倾听默认|恢复主动建议|"
    r"\b(?:reset|cancel|disable|turn\s+off|remove)\s+(?:the\s+)?listen[- ]only(?:\s+(?:default|mode))?\b|"
    r"\byou\s+can\s+offer\s+advice\s+again\b",
    re.IGNORECASE,
)
_ENABLE_LISTEN_PREF_RE = re.compile(
    r"(?:以后|每次|长期|一直)?默认只(?:听我说|倾听)|"
    r"(?:以后|每次|长期)只(?:听我说|倾听)|"
    r"开启默认只(?:听我说|倾听)|默认(?:倾听|只听)模式|"
    r"\b(?:always\s+)?(?:just\s+)?listen[- ]only\s+by\s+default\b|"
    r"\bdefault\s+to\s+listen[- ]only(?:\s+mode)?\b|"
    r"\b(?:enable|set)\s+listen[- ]only\s+(?:default|mode)\b",
    re.IGNORECASE,
)
_RESET_QUESTIONS_PREF_RE = re.compile(
    r"(?:取消|关闭|重置)(?:默认)?(?:不提问|零提问|提问限制)|恢复(?:默认)?提问|以后可以提问了|"
    r"\b(?:reset|remove|clear)\s+(?:the\s+)?question\s+limit\b|"
    r"\ballow\s+questions\s+(?:again|by\s+default)\b",
    re.IGNORECASE,
)
_NO_QUESTIONS_PREF_RE = re.compile(
    r"(?:以后|每次|长期|一直|默认)(?:每次|都)?(?:别|不要|不)提问|"
    r"(?:以后|每次|长期|一直|默认)(?:每次|都)?(?:别|不要)问问题|"
    r"以后每次别问了|"
    r"\b(?:never|do\s+not|don['’]?t)\s+ask\s+(?:me\s+)?questions(?:\s+by\s+default)?\b|"
    r"\bno\s+questions\s+by\s+default\b|"
    r"\b(?:stop\s+asking\s+questions\s+by\s+default|always\s+set\s+max\s+questions\s+to\s+0|default\s+to\s+zero\s+questions)\b",
    re.IGNORECASE,
)
_ONE_QUESTION_PREF_RE = re.compile(
    r"(?:以后|每次|默认)(?:最多)?(?:问|提)一个问题|"
    r"\b(?:allow\s+(?:at\s+most\s+)?1\s+question\s+per\s+turn|max\s+questions\s+per\s+turn\s*(?:=|:|to)?\s*1)\b",
    re.IGNORECASE,
)

_ZH_BOUNDARY_NEG_RE = re.compile(
    r"(?<![分区个识])别(?:再|主动)?(?:问|提|给|教|说|聊|追|管|劝|建议|替)|不要(?:再|主动)?|"
    r"不(?:想|希望)[^，,。！？!?]{0,8}(?:被问|你问|提|聊|给.{0,4}建议|要.{0,4}建议|听.{0,4}建议)"
)
_ZH_BOUNDARY_ALLOW_RE = re.compile(r"可以问我|允许.*问|可以.*建议")
_ZH_BOUNDARY_REVOKE_RE = re.compile(r"(?:取消|撤销).*(?:限制|边界|不要|别问)")
_ZH_BOUNDARY_TARGET_RE = re.compile(
    r"论文|时间(?:管理|安排)?|安排时间|"
    r"(?:数学|英语|物理|化学|语文)?(?:月考|期中|期末|模考|一模|二模|三模|中考|高考|测验|考试|成绩|分数|排名|名次)|"
    r"选科|志愿|专业|分班|作业|刷题|补习|同桌|室友|舍友|同学|朋友|老师|班主任|"
    r"睡眠|熬夜|睡前|身材|外貌|体重|爸妈|父母|家长|家人|进度|学习|工作|感情"
)
_ZH_BOUNDARY_ALL_TOPICS_RE = re.compile(r"(?:任何|所有|都别).*(?:建议|办法)")
_ZH_BOUNDARY_GENERIC_RE = re.compile(
    r"(?<![分区个识])(?:别|不要)(?:再|主动)?(?:问|提|聊|谈|说|管)(?:我)?([\u4e00-\u9fff]{2,6})"
)
_ZH_BOUNDARY_ADVICE_RE = re.compile(
    r"建议|教我|安排时间|办法|告诉我.*(?:选|怎么|必须)|替我(?:选|决定|安排)"
)
_ZH_BOUNDARY_PERSISTENT_RE = re.compile(r"以后|永远|长期|一直")
_ZH_BOUNDARY_TOPIC_RE = re.compile(r"这(?:个|件).*话题|这个话题")
_ZH_GENERIC_STOPWORDS = frozenset(
    {"建议", "办法", "这些", "那些", "这个", "那个", "什么", "怎么", "怎样", "如何", "别人"}
)

_EN_BOUNDARY_REVOKE_RE = re.compile(
    r"\b(?:cancel|remove|lift|clear)\b.{0,24}\b(?:boundary|limit|restriction)\b|\byou can give advice again\b",
    re.IGNORECASE,
)
_EN_BOUNDARY_ALLOW_RE = re.compile(r"\byou can (?:ask|give advice|suggest)\b", re.IGNORECASE)
_EN_BOUNDARY_NO_ADVICE_RE = re.compile(
    r"\bno (?:study )?(?:tips|advice)\b|\bdon['’]?t give(?: me)?(?: any)? (?:study )?(?:tips|advice)\b|"
    r"\bjust listen\b|\bno suggestions?\b",
    re.IGNORECASE,
)
_EN_BOUNDARY_NO_PROBE_RE = re.compile(
    r"\bstop asking\b|\bdon['’]?t ask(?: me)?(?: about)?\b",
    re.IGNORECASE,
)
_EN_BOUNDARY_NO_MENTION_RE = re.compile(r"\bdon['’]?t (?:mention|bring up)\b", re.IGNORECASE)
_EN_BOUNDARY_TARGETS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:mom|dad|mother|father|parents|family)\b", re.IGNORECASE), "父母"),
    (re.compile(r"\b(?:exam|exams|test|grade|grades|score|rank)\b", re.IGNORECASE), "考试"),
    (re.compile(r"\b(?:study tips|study|homework)\b", re.IGNORECASE), "学习"),
    (re.compile(r"\b(?:sleep|bedtime)\b", re.IGNORECASE), "睡眠"),
    (re.compile(r"\b(?:classmate|friend|roommate|teacher|school)\b", re.IGNORECASE), "同学"),
    (re.compile(r"\b(?:future|major|college|career)\b", re.IGNORECASE), "未来"),
    (
        re.compile(r"\b(?:appearance|looks|weight|body image|self[- ]image)\b", re.IGNORECASE),
        "外貌",
    ),
    (
        re.compile(r"\b(?:time management|schedule|timetable|time plan)\b", re.IGNORECASE),
        "时间管理",
    ),
    (re.compile(r"\b(?:name|nickname)\b", re.IGNORECASE), "名字"),
    (re.compile(r"\b(?:any (?:tips|advice)|everything)\b", re.IGNORECASE), "all_topics"),
)
_EN_BOUNDARY_TEMP_RE = re.compile(
    r"\b(?:today|tonight|this topic|right now|for now|this time)\b", re.IGNORECASE
)
_EN_BOUNDARY_PERSIST_RE = re.compile(r"\b(?:always|forever|from now on)\b", re.IGNORECASE)
_EN_BOUNDARY_TODAY_RE = re.compile(r"\b(?:today|tonight)\b", re.IGNORECASE)
_EN_BOUNDARY_TOPIC_RE = re.compile(r"\bthis topic\b", re.IGNORECASE)

_ZH_NICKNAME_RE = re.compile(
    r"(?:我叫|叫我|我的名字(?:是|叫))([\u4e00-\u9fffA-Za-z]{1,12})(?:[，。！!]|就好|就行|吧|$)"
)
_EN_NICKNAME_RE = re.compile(
    r"\b(?:call me|my name is)\s+([A-Za-z][A-Za-z0-9_-]{0,15})"
    r"(?:\s*,?\s*not\s+[A-Za-z][A-Za-z0-9_-]{0,15})?(?=[.,!?\s]|$)",
    re.IGNORECASE,
)

_NEGATIVE_FEEDBACK_RE = re.compile(
    r"(?:刚才|这个|这样|那个).*(?:没用|没帮助|不舒服|不喜欢)|"
    r"\b(?:(?:wasn['’]?t|not)\s+helpful|didn['’]?t\s+help|stop\s+doing\s+that|"
    r"(?:don['’]?t|do\s+not)\s+like\s+(?:that|this))\b",
    re.IGNORECASE,
)
_POSITIVE_FEEDBACK_RE = re.compile(
    r"有帮助|帮到我|挺好|好多了|"
    r"\b(?:that helped|helpful|feel better|feeling better|"
    r"(?:that|this|it)\s+(?:(?:step|card|tip|advice|suggestion|exercise|pause|way|approach|method)\s+)?"
    r"(?:really\s+)?helped)\b",
    re.IGNORECASE,
)
_EXPLICIT_FEEDBACK_RE = re.compile(
    r"刚才.*(?:问|建议|练习)|这个(?:办法|练习)|这样(?:问|说)|"
    r"\b(?:that|this)\s+(?:step|card|tip|advice|suggestion|exercise|pause|way|approach|method)\b|"
    r"\b(?:that|it)\s+(?:really\s+)?(?:helped|didn['’]?t\s+help|was(?:n['’]?t|\s+not)?\s+helpful)\b|"
    r"\b(?:don['’]?t\s+like|stop\s+doing)\s+that\b",
    re.IGNORECASE,
)

_FACTUAL_CORRECTION_RE = re.compile(
    r"你(?:记|说)错|(?:刚才|之前)(?:我)?说错了|更正|记错了|"
    r"\b(?:wrong name|you remembered wrong|you got (?:it|that|my name) wrong|i corrected)\b",
    re.IGNORECASE,
)
_CLARIFICATION_CUE_RE = re.compile(
    r"(?<!是)不是.*(?:而是|我是|其实|只是)|"
    r"\b(?:not\s+\w+\s*,\s*just|call me [A-Za-z][A-Za-z0-9_-]{0,15}\s*,?\s*not)\b",
    re.IGNORECASE,
)

_ZERO_QUESTION_CUE_RE = re.compile(
    r"\b(?:stop asking|just listen|no questions)\b|"
    r"\bdon['’]?t ask(?: me)?(?: any)? questions\b|"
    r"别问了|别再问了|先别问了?|只是?想说说",
    re.IGNORECASE,
)

_ACTION_WRAPUP_BLOCK_RE = re.compile(
    r"(?:没好转|没用|没有用|没帮助|更糟|还是好难受|还是很焦虑|反正|随便吧|"
    r"\b(?:not|never|didn['’]?t|wasn['’]?t|no|whatever)\b)",
    re.IGNORECASE,
)
_ACTION_WRAPUP_RE = re.compile(
    r"(?:好多了|轻松(?:多了|一点|了)|踏实(?:多了|一点|了)|松了口气|心里舒服(?:多了|一点)|"
    r"心定了|有方向了|清楚(?:多了|一点)|这样就(?:够了|行了|挺好)|先这样吧|可以了谢谢|谢谢你|帮到我了|感觉好(?:多了|一点)|"
    r"\b(?:feel(?:ing)?\s+(?:much\s+)?(?:better|calmer|lighter|relieved|steadier)|"
    r"(?:a\s+bit|a\s+little)\s+(?:better|calmer|lighter)|that\s+(?:really\s+)?helped|"
    r"that['’]?s\s+(?:enough|helpful|good)\s+for\s+now|i['’]?m\s+good\s+for\s+now|"
    r"makes\s+sense\s+now|got\s+it,?\s*thanks|thank\s+you(?:\s+so\s+much)?|"
    r"we\s+can\s+wrap\s+up|good\s+place\s+to\s+(?:stop|pause))\b)",
    re.IGNORECASE,
)


def _infer_text_language(text: str) -> Literal["en", "zh"] | None:
    cjk_count = len(_CJK_RE.findall(text))
    ascii_count = len(_ASCII_ALPHA_RE.findall(text))
    if cjk_count == 0 and ascii_count == 0:
        return None
    if cjk_count > 0 and (ascii_count == 0 or cjk_count * 3 >= ascii_count):
        return "zh"
    return "en"


def detect_language(
    text: str,
    *,
    history: list[dict] | None = None,
    fallback: Literal["en", "zh"] = "en",
) -> Literal["en", "zh"]:
    """Detect whether an utterance is primarily Chinese or English, falling back to recent history."""
    detected = _infer_text_language(text or "")
    if detected is not None:
        return detected
    if history:
        for row in reversed(history):
            if row.get("role") == "user":
                hist_lang = _infer_text_language(str(row.get("text", "")))
                if hist_lang is not None:
                    return hist_lang
        for row in reversed(history):
            hist_lang = _infer_text_language(str(row.get("text", "")))
            if hist_lang is not None:
                return hist_lang
    return fallback


def matches_transition(
    name: str,
    text: str,
    config_rules: dict[str, tuple[re.Pattern[str], ...]] | None = None,
) -> bool:
    """Match bilingual dialogue transition intents with negation/distress guards on consent."""
    stripped = (text or "").strip()
    if not stripped:
        return False
    if name == "agree" and (
        matches_transition("refuse", stripped, config_rules)
        or matches_transition("quiet", stripped, config_rules)
        or matches_transition("change_topic", stripped, config_rules)
        or _AGREE_BLOCK_RE.search(stripped)
    ):
        return False
    zh_rules = config_rules if config_rules is not None else _default_rules_transitions()
    if name == "exercise_ask":
        patterns = (_EXERCISE_ASK_RE, *zh_rules.get("exercise_ask", ()))
        return any(p.search(stripped) for p in patterns)
    patterns = (*zh_rules.get(name, ()), *EN_TRANSITIONS.get(name, ()))
    return any(pattern.search(stripped) for pattern in patterns)


def detect_preference_updates(text: str) -> dict[str, bool | int | None]:
    """Extract explicit bilingual cross-session companionship preference directives."""
    updates: dict[str, bool | int | None] = {}
    if _RESET_ALL_PREF_RE.search(text):
        return {"listen_only_default": False, "max_questions_per_turn": None}

    if _RESET_LISTEN_PREF_RE.search(text):
        updates["listen_only_default"] = False
    elif _ENABLE_LISTEN_PREF_RE.search(text):
        updates["listen_only_default"] = True

    if _RESET_QUESTIONS_PREF_RE.search(text):
        updates["max_questions_per_turn"] = None
    elif _NO_QUESTIONS_PREF_RE.search(text):
        updates["max_questions_per_turn"] = 0
    elif _ONE_QUESTION_PREF_RE.search(text):
        updates["max_questions_per_turn"] = 1
    return updates


def _parse_english_boundary(
    text: str, turn_id: int, *, now: datetime, tz: ZoneInfo
) -> MemoryCandidate | None:
    en_revoke = _EN_BOUNDARY_REVOKE_RE.search(text)
    en_allow = _EN_BOUNDARY_ALLOW_RE.search(text)
    en_no_advice = _EN_BOUNDARY_NO_ADVICE_RE.search(text)
    en_no_probe = _EN_BOUNDARY_NO_PROBE_RE.search(text)
    en_no_mention = _EN_BOUNDARY_NO_MENTION_RE.search(text)
    if not (en_revoke or en_allow or en_no_advice or en_no_probe or en_no_mention):
        return None
    target = "current_topic"
    for pattern, mapped in _EN_BOUNDARY_TARGETS:
        if pattern.search(text):
            target = mapped
            break
    rule = (
        "revoke"
        if en_revoke
        else "allow"
        if en_allow
        else "no_advice"
        if en_no_advice
        else "no_memory_mention"
        if en_no_mention
        else "no_topic_probe"
    )
    scope, expiry = "session", None
    temporary_cue = _EN_BOUNDARY_TEMP_RE.search(text)
    if _EN_BOUNDARY_PERSIST_RE.search(text) and target != "current_topic":
        scope = "persistent"
    elif _EN_BOUNDARY_TODAY_RE.search(text):
        scope = "until_time"
        tomorrow = now.astimezone(tz).date() + timedelta(days=1)
        expiry = datetime.combine(tomorrow, time.min, tz).astimezone(timezone.utc)
    elif _EN_BOUNDARY_TOPIC_RE.search(text):
        scope = "topic"
    elif (
        rule in ("no_advice", "no_memory_mention")
        and target != "current_topic"
        and not temporary_cue
    ):
        scope = "persistent"
    return MemoryCandidate(
        kind="interaction_boundary",
        key=f"{rule}:{target}",
        value=text[:500],
        source_refs=(
            EvidenceRef(
                kind="user_turn", id=turn_id, claim="Explicit user boundary", quote=text[:300]
            ),
        ),
        scope=scope,
        expires_at=expiry,
        valid_from=now,
        target=target,
        boundary_rule=rule,
        mention_policy="avoid_proactive",
    )


def parse_explicit_boundary(
    text: str,
    turn_id: int,
    *,
    now: datetime,
    tz: ZoneInfo,
) -> MemoryCandidate | None:
    """Parse explicit bilingual interaction boundaries preserving concept clusters and scopes."""
    negative = _ZH_BOUNDARY_NEG_RE.search(text)
    allow = _ZH_BOUNDARY_ALLOW_RE.search(text)
    revoke = _ZH_BOUNDARY_REVOKE_RE.search(text)
    if not (negative or allow or revoke):
        return _parse_english_boundary(text, turn_id, now=now, tz=tz)

    target_match = _ZH_BOUNDARY_TARGET_RE.search(text)
    target = target_match.group() if target_match else None
    if target is None and _ZH_BOUNDARY_ALL_TOPICS_RE.search(text):
        target = "all_topics"
    elif target is None:
        generic = _ZH_BOUNDARY_GENERIC_RE.search(text)
        if generic:
            phrase = re.sub(r"(?:的事|事情|问题|话题|了吧|了吗|了|啊|呀)$", "", generic.group(1))
            if len(phrase) >= 2 and phrase not in _ZH_GENERIC_STOPWORDS:
                target = phrase
    target = target or "current_topic"
    target = "时间管理" if target in ("时间", "安排时间", "时间安排") else target
    rule = (
        "revoke"
        if revoke
        else "allow"
        if allow
        else "no_advice"
        if _ZH_BOUNDARY_ADVICE_RE.search(text)
        else "no_topic_probe"
    )
    scope, expiry = "session", None
    if _ZH_BOUNDARY_PERSISTENT_RE.search(text) and target not in ("current_topic",):
        scope = "persistent"
    elif "今天" in text:
        scope = "until_time"
        tomorrow = now.astimezone(tz).date() + timedelta(days=1)
        expiry = datetime.combine(tomorrow, time.min, tz).astimezone(timezone.utc)
    elif _ZH_BOUNDARY_TOPIC_RE.search(text):
        scope = "topic"
    return MemoryCandidate(
        kind="interaction_boundary",
        key=f"{rule}:{target}",
        value=text[:500],
        source_refs=(
            EvidenceRef(kind="user_turn", id=turn_id, claim="明确交互边界", quote=text[:300]),
        ),
        scope=scope,
        expires_at=expiry,
        valid_from=now,
        target=target,
        boundary_rule=rule,
        mention_policy="avoid_proactive",
    )


_NAME_MENTION_RE = re.compile(r"我叫|叫我|名字|\b(?:call me|my name is)\b", re.IGNORECASE)


def extract_nickname(text: str) -> str | None:
    """Extract an explicitly stated Chinese or English preferred nickname."""
    match = _ZH_NICKNAME_RE.search(text) or _EN_NICKNAME_RE.search(text)
    return match.group(1) if match else None


def mentions_nickname(text: str) -> bool:
    """Return True when text refers to or corrects the user's preferred name."""
    return extract_nickname(text) is not None or bool(_NAME_MENTION_RE.search(text))


def detect_feedback_signal(text: str) -> tuple[Literal["positive", "negative"] | None, bool]:
    """Detect user feedback valence and whether it explicitly attributes a recent output."""
    negative = bool(_NEGATIVE_FEEDBACK_RE.search(text))
    positive = bool(_POSITIVE_FEEDBACK_RE.search(text))
    if not (positive or negative):
        return None, False
    explicit = bool(_EXPLICIT_FEEDBACK_RE.search(text))
    return ("negative" if negative else "positive"), explicit


def detect_correction_cues(text: str) -> tuple[bool, bool]:
    """Return (factual_cue, clarification_cue) for user corrections."""
    return bool(_FACTUAL_CORRECTION_RE.search(text)), bool(_CLARIFICATION_CUE_RE.search(text))


def is_zero_question_cue(text: str) -> bool:
    """Return True when the user asks the companion to stop asking questions or just listen."""
    return bool(_ZERO_QUESTION_CUE_RE.search(text))


def is_action_relief_wrapup(text: str) -> bool:
    """Return True when the user indicates relief or readiness to wrap up an action step."""
    if _ACTION_WRAPUP_BLOCK_RE.search(text):
        return False
    return bool(_ACTION_WRAPUP_RE.search(text))
