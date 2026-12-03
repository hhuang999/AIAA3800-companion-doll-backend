"""Literal English calendar requests share the existing source-checked schedule store."""

import re
from dataclasses import dataclass
from datetime import time, timedelta

from .names import introduction

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DAY = r"(?:the day after tomorrow|tomorrow|today|(?:this |next )?(?:" + "|".join(WEEKDAYS) + r"))"
COMMAND = re.compile(
    r"^(?:(?:can|could|would) you\s+)?(?:please\s+)?(?:remember|make a note of)\b[ ,:]*(.*)$",
    re.IGNORECASE,
)
REFERENCE = re.compile(r"(?:this|that|it)(?: (?:plan|event|for me))?", re.IGNORECASE)
TRAILING = re.compile(
    r"^(.+?)[,.!]\s*(?:(?:can|could) you |please )?remember (?:this|that|it)$", re.IGNORECASE
)
ACTIVITY = r"(?:(?:an? |my |the )?(?:(?:math|science|english|school|class|team|choir|soccer|piano|biology|final) ){0,3}(?:presentation|rehearsal|exam|test|practice|concert|meeting|interview|recital|match|class|competition|game))"
VERB = r"i (?:have|will have|have to (?:attend|give|take)|will (?:attend|give|take))"
CLOCK = r"(?:(?:\s+at\s+|\s*@\s*)(?P<hour>1[0-2]|0?[1-9])(?::(?P<minute>[0-5][0-9]))?\s*(?P<ampm>[ap])\s*\.?\s*m\s*\.?)?"
ONES = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
WORD_NUMBERS = {word: n for n, word in enumerate(ONES)}
for tens, word in [(20, "twenty"), (30, "thirty"), (40, "forty"), (50, "fifty")]:
    WORD_NUMBERS[word] = tens
    for units in range(1, 10):
        WORD_NUMBERS[f"{word} {ONES[units]}"] = tens + units
NUM_WORD = "|".join(sorted(WORD_NUMBERS, key=len, reverse=True)).replace(" ", "[ -]")
SPOKEN_CLOCK = re.compile(
    rf"(?P<at>\s+at\s+|@)(?P<hour>{NUM_WORD}|\d{{1,2}})"
    rf"(?:(?:[: ]|[- ])(?P<minute>{NUM_WORD}|\d{{2}}))?\s*"
    r"(?P<period>a\.?\s*m\.?|p\.?\s*m\.?|in the morning|in the afternoon|in the evening)$",
    re.IGNORECASE,
)


def normalize_clock(match):
    def number(value):
        return int(value) if value.isdecimal() else WORD_NUMBERS[value.lower().replace("-", " ")]

    hour = number(match["hour"])
    minute = number(match["minute"]) if match["minute"] else 0
    period = match["period"].lower()
    suffix = "am" if period.startswith("a") or period.endswith("morning") else "pm"
    return f" at {hour}:{minute:02d} {suffix}"


EVENTS = [
    re.compile(rf"{VERB} (?P<action>{ACTIVITY}) (?:on )?(?P<day>{DAY}){CLOCK}", re.IGNORECASE),
    re.compile(rf"(?:on )?(?P<day>{DAY})[, ]+{VERB} (?P<action>{ACTIVITY}){CLOCK}", re.IGNORECASE),
]
TIME_QUESTION = re.compile(
    rf"(?:what (?:a |uh |um )?time is|when is|when['’]s|(?:do you remember|what is|what['’]s) the time (?:of|for)) (?:my|the) (?P<activity>{ACTIVITY})(?: (?:on )?(?P<day>{DAY}))?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Event:
    action: str
    day: str
    clock: time | None
    quote: str


def event(text):
    clause = text.strip(" \t\n.!！。")
    name = introduction(clause)
    if name:
        remainder = re.match(r",?\s+and\s+(.+)$", clause[name.end() :], re.IGNORECASE)
        if not remainder:
            return None
        clause = remainder[1]
    spoken = re.sub(r"^(?:um|uh|hey|well)[, ]+", "", clause, flags=re.IGNORECASE)
    spoken = re.sub(r",\s*", " ", spoken)
    spoken = re.sub(r"\s+", " ", spoken).strip()
    spoken = SPOKEN_CLOCK.sub(normalize_clock, spoken)
    for pattern in EVENTS:
        match = pattern.fullmatch(spoken)
        if match:
            clock = None
            if match["hour"]:
                hour = int(match["hour"]) % 12 + (12 if match["ampm"].lower() == "p" else 0)
                clock = time(hour, int(match["minute"] or 0))
            return Event(match["action"], match["day"], clock, clause)
    return None


def time_question(text):
    question = text.strip(" .!?")
    indirect = re.fullmatch(
        r"(?:do you (?:still )?(?:know|remember)|can you tell me) (?:what time|when) (.+?) is",
        question,
        re.IGNORECASE,
    )
    if indirect:
        question = "what time is " + indirect[1]
    return TIME_QUESTION.fullmatch(question)


QUESTION = re.compile(
    rf"(?:(?:do you|can you) (?:still )?remember )?(?:what(?:'s| is) (?:on )?my (?:schedule|calendar)|what (?:plans )?do i have|what (?:am i|i am|i'm) (?:doing|supposed to do)|what (?:did i say )?i (?:have|had) planned)(?: (?:scheduled|planned))? (?:for |on )?(?P<day>{DAY})",
    re.IGNORECASE,
)


def english_request(text):
    is_question = text.rstrip().endswith(("?", "？"))
    text = text.strip(" .!?,").replace("’", "'")
    match = COMMAND.fullmatch(text)
    if match:
        if is_question and not re.match(r"^(?:can|could|would) you ", text, re.IGNORECASE):
            return None
        content = match[1]
        return (
            ""
            if REFERENCE.fullmatch(content)
            else re.sub(r"^that\s+", "", content, flags=re.IGNORECASE)
        )
    reminder = re.fullmatch(
        r"(.+?)[,.!]\s*(?:do|will) you remember(?: (?:that|this|it))?", text, re.IGNORECASE
    )
    if reminder and event(reminder[1]):
        return reminder[1]
    match = TRAILING.fullmatch(text)
    return match[1] if match else None


def resolve(token, today):
    token = token.lower()
    offsets = {"today": 0, "tomorrow": 1, "the day after tomorrow": 2}
    if token in offsets:
        return today + timedelta(days=offsets[token])
    weekday = WEEKDAYS.index(token.split()[-1])
    days = weekday - today.weekday()
    if token.startswith("next "):
        days += 7
    elif not token.startswith("this "):
        days %= 7
    return today + timedelta(days=days)


def question_day(text, today):
    match = QUESTION.fullmatch(text.strip(" .!?").replace("’", "'"))
    return resolve(match["day"], today) if match else None


def day_label(day):
    return f"{day:%A, %B} {day.day}"
