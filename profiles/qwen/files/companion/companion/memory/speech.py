"""Compare only memory-relevant details on a selective second listen."""

import re

from . import english_dates, names
from .schedules import DAY_SEARCH, calendar_day, number, request

NAME_OR_PLAN = re.compile(
    r"(?:我(?:叫|的名字)|叫我|记住|记下|记一下|改到|改成|取消|别记|不要记|不用.*记|"
    r"\b(?:call me|my name(?: is|['’]s)|remember|make a note|reschedule|cancel)\b)",
    re.IGNORECASE,
)
NEGATED = re.compile(
    r"(?:不要|不用|别|不想)(?:再|帮我)?记|\b(?:never|do not|don['’]t) (?:save|remember|store)\b",
    re.IGNORECASE,
)
QUALIFIED = re.compile(
    r"也许|可能|不一定|不去|不再|不用去|取消|(?:我|他|她)(?:不想|没有)|如果|"
    r"\b(?:might|maybe|if|cancelled|canceled|(?:don't|don’t|do not|won't|won’t|will not|no longer) (?:have|go|attend))\b",
    re.IGNORECASE,
)
THIRD_PARTY = re.compile(
    r"(?:我(?:的)?(?:同桌|同学|朋友|妹妹|弟弟|妈妈|爸爸|老师|姐姐|哥哥))|"
    r"\bmy (?:friend|teacher|sister|brother|mother|father|cousin)\b",
    re.IGNORECASE,
)


UNCLEAR_QUERY = re.compile(
    r"(?:what(?:['’]s| is) my (?:man|men|nam|nane)|"
    r"(?:do you (?:still )?remember|what(?:['’]s| is)) .*\b(?:the my|all the my)\b.*)[?.! ]*",
    re.IGNORECASE,
)
EN_DAY = re.compile(r"\b" + english_dates.DAY + r"\b", re.IGNORECASE)
ZH_CLOCK = re.compile(
    r"(早上|上午|中午|下午|晚上|傍晚|凌晨)?\s*([零一二两三四五六七八九十\d]{1,3})"
    r"(?:点(半|[零一二两三四五六七八九十\d]{1,3}分?)?|[:：]([0-5]\d))"
)
REPEAT = {
    "en": {
        "name": "What should I call you? You can say ‘Call me’ and your name.",
        "plan": "Could you repeat the plan you'd like me to save, with the day and time?",
        "intent": "Would you like me to remember that? If so, please tell me what to save.",
        "recall": "What would you like me to recall: your name, a plan, or something else?",
    },
    "zh": {
        "name": "我该怎么称呼你？可以再说一次“叫我”加上你的名字。",
        "plan": "我没听清安排。可以把你要我记住的日期、时间和活动再说一遍吗？",
        "intent": "这件事你想让我记住吗？想记的话，请再说一次要记什么。",
        "recall": "你想问我记得哪件事？是你的称呼、之前的安排，还是别的事？",
    },
}


def second_listen(text):
    if UNCLEAR_QUERY.fullmatch(text.strip()):
        return True
    return bool(
        NAME_OR_PLAN.search(text)
        and (
            DAY_SEARCH.search(text)
            or EN_DAY.search(text)
            or names.spoken_name(text)
            or NEGATED.search(text)
        )
    )


def detail(text, today):
    name = names.spoken_name(text)
    zh = DAY_SEARCH.search(text)
    en = EN_DAY.search(text)
    day = calendar_day(zh[0], today) if zh else english_dates.resolve(en[0], today) if en else None
    clock = None
    clean = text.strip().rstrip(".!?。！？ ").lower()
    spoken = english_dates.SPOKEN_CLOCK.search(clean)
    if spoken:
        clock = english_dates.normalize_clock(spoken).strip()
    elif m := ZH_CLOCK.search(text):
        hour = number(m[2])
        mins = 30 if m[3] == "半" else number((m[3] or m[4] or "0").rstrip("分"))
        if hour < 12 and m[1] in ("下午", "晚上", "傍晚"):
            hour += 12
        if hour == 12 and m[1] == "凌晨":
            hour = 0
        clock = (hour, mins)
    return name[1].casefold() if name else None, day, clock


def disagreement(first, second, today):
    """The first transcript is immutable. Cosmetic differences require no action."""
    if not second:
        return "recall" if UNCLEAR_QUERY.fullmatch(first.strip()) else None
    if bool(NEGATED.search(first)) != bool(NEGATED.search(second)):
        return "intent"
    if UNCLEAR_QUERY.fullmatch(first.strip()):
        return "recall"
    if bool(QUALIFIED.search(first)) != bool(QUALIFIED.search(second)) or bool(
        THIRD_PARTY.search(first)
    ) != bool(THIRD_PARTY.search(second)):
        return "intent"

    def plan_issue():
        return "plan" if request(first) is not None and request(second) is not None else "intent"

    before, after = detail(first, today), detail(second, today)
    for a, b, kind in zip(before, after, ("name", "plan", "plan")):
        if a is not None and b is not None and a != b:
            return plan_issue() if kind == "plan" else kind
    if before[1] and after[1]:
        categories = (
            r"考试|测验|\b(?:exam|test)\b",
            r"排练|彩排|\brehearsal\b",
            r"开会|会议|\bmeeting\b",
            r"比赛|联赛|\b(?:match|competition)\b",
        )

        def activity(s):
            return {i for i, pat in enumerate(categories) if re.search(pat, s, re.IGNORECASE)}

        a, b = activity(first), activity(second)
        if len(a) == len(b) == 1 and a != b:
            return plan_issue()
    return None


def recall_hint(alternate):
    """Only a read-only, recognized question can be offered as an interpretation."""
    if names.asked(alternate):
        return "What's my name?"
    match = english_dates.time_question(alternate)
    if match:
        day = " " + match["day"] if match["day"] else ""
        return f"What time is my {match['activity']}{day}?"
    return None
