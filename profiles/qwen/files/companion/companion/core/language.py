"""Choose the spoken language once per turn, independently of stored conversation text."""

import re
from typing import Literal

Language = Literal["zh", "en"]
HAN = re.compile(r"[\u3400-\u9fff]")
WORD = re.compile(r"[a-z]+(?:['’][a-z]+)?", re.IGNORECASE)
REQUEST = re.compile(
    r"(?:^|[.!?。！？,，]\s*)(?:(?:please\s+)?(?:(?:can|could|would) you\s+)?(?:please\s+)?"
    r"(?:(?:can|could) we\s+)?(?:speak|reply|respond|answer|talk)(?:\s+to me)?\s+(?:in\s+)?"
    r"(?P<english>english|chinese|mandarin)\b|"
    r"(?:请|麻烦|可以|能不能|请你|我想让你)?(?:你)?(?:用|换成|切换到)(?P<chinese>英语|英文|中文|汉语|普通话)"
    r"(?:回复|回答|说|交流|聊|[，,。！？!?]|$))",
    re.IGNORECASE,
)


def english_speech(text: str) -> bool:
    """Single-language English synthesis hint for this bilingual voice service."""
    return bool(WORD.search(text)) and all(not char.isalpha() or char.isascii() for char in text)


def reply_language(text: str, hint: str | None, previous: Language) -> Language:
    text = text.strip()
    request = REQUEST.search(text)
    if request:
        language = (request["english"] or request["chinese"]).lower()
        return "en" if language in ("english", "英语", "英文") else "zh"
    words = WORD.findall(text)
    han = len(HAN.findall(text))
    if words and not han:
        return "en"
    if han and not words:
        return "zh"
    if words and han:
        # One borrowed word (e.g. presentation) does not switch a Mandarin sentence.
        if len(words) >= 3 and len(words) >= han:
            return "en"
        if han >= 3 and han >= len(words) * 2:
            return "zh"
    lang = (hint or "").lower().replace("_", "-").split("-")[0]
    if lang in ("en", "english"):
        return "en"
    if lang in ("zh", "chinese", "mandarin"):
        return "zh"
    return ("en" if len(words) > han else "zh") if words and han else previous
