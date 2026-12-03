"""Explicit forms of address and direct questions about the user's own name."""

import re

from companion.cognition.base import EvidenceRef

from .models import MemoryCandidate

EN = re.compile(
    r"^(?i:(?:please )?call me|you (?:can|may) call me|my name is|my name['’]s)\s+"
    r"(?!(?i:not|never|actually not)\b)(?P<name>[A-Za-z]+(?:[-'’][A-Za-z]+)*(?: [A-Z][a-z]+(?:[-'’][A-Za-z]+)*){0,2})"
    r"(?=\s*(?:[,.!;]|$)|\s+and\s+)",
)
ZH = re.compile(
    r"^(?:(?:嗯|你好|嗨)[，, ]*)?(?:我叫|(?:你可以|请)?叫我|我的名字(?:是|叫))\s*"
    r"(?!(?:什么|啥|不是|别|不要))([\u4e00-\u9fffA-Za-z]{1,12}?)(?=\s*(?:[，,。！!]|$)|而且|然后)"
)
QUESTION = re.compile(
    r"(?:what(?:['’]s| is) my (?:name|nickname)|(?:do you (?:still )?(?:remember|know) )?my name|"
    r"what (?:did i (?:say my name (?:is|was)|ask you to call me)|do you call me)|"
    r"(?:你(?:还)?(?:记得|知道))?我(?:叫(?:什么|啥)(?:名字)?|的名字(?:是|叫)(?:什么|啥))(?:吗)?)",
    re.IGNORECASE,
)
NO_SAVE = re.compile(
    r"\b(?:do not|don['’]t|never) (?:save|store|remember|call me)\b", re.IGNORECASE
)


def introduction(text):
    if NO_SAVE.search(text):
        return None
    match = EN.match(text.strip())
    if match and match["name"].casefold() not in {
        "later",
        "tomorrow",
        "back",
        "now",
        "again",
        "tonight",
        "sometime",
        "soon",
        "please",
    }:
        return match
    return None


def spoken_name(text):
    if re.search(r"(?:不要|别|不用)(?:帮我)?(?:记|保存|叫我)", text):
        return None
    return introduction(text) or ZH.match(text.strip())


def remember(memory, state, text, turn_id, *, after_prompt=False):
    match = spoken_name(text)
    if not match and after_prompt:
        bare = text.strip(" ,.。！!")
        if bare.casefold() not in {
            "yes",
            "no",
            "okay",
            "ok",
            "sure",
            "thanks",
            "stop",
            "maybe",
            "bye",
            "later",
            "nothing",
            "sorry",
            "never",
            "fine",
            "forget",
            "hello",
            "what",
        }:
            match = re.fullmatch(
                r"([A-Z][a-z]+(?:[-'][A-Za-z]+)?|[赵钱孙李周吴郑王张陈林刘徐马朱胡何高黄][\u4e00-\u9fff]{1,2})",
                bare,
            )
    if not match:
        return None
    candidate = MemoryCandidate(
        kind="fact_preference",
        key="nickname",
        value=match[1],
        source_refs=(
            EvidenceRef(
                kind="user_turn", id=turn_id, claim="User gave a form of address", quote=match[0]
            ),
        ),
        scope="persistent",
        mention_policy="allowed",
    )
    (result,) = memory.commit((candidate,), state, turn_id)
    return match[1] if result.startswith(("accepted:", "duplicate:")) else None


def asked(text):
    return bool(QUESTION.fullmatch(text.strip(" \t\n。？?!！.,")))


def recall(text, bundle, state):
    if not asked(text) or any(b.boundary_rule == "no_memory_mention" for b in bundle.boundaries):
        return None
    name = next(
        (
            m.value
            for m in bundle.items
            if m.key == "nickname"
            and m.kind == "fact_preference"
            and m.epistemic_status == "stated"
        ),
        None,
    )
    if name:
        return (
            f"You asked me to call you {name}."
            if state.reply_language == "en"
            else f"你让我叫你{name}。"
        )
    return None


def name_only(text):
    match = spoken_name(text)
    return bool(match and not text.strip()[match.end() :].strip(" ,.。！!"))


def readback(text, bundle, state):
    match = spoken_name(text)
    if not match or not any(
        m.kind == "fact_preference" and m.key == "nickname" and m.value == match[1]
        for m in bundle.items
    ):
        return None
    return (
        f"I'll call you {match[1]}." if state.reply_language == "en" else f"好，我叫你{match[1]}。"
    )
