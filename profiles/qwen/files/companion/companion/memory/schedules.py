"""Explicit calendar controls. Resolve dates from the timestamp of the user's words."""

import re
from datetime import date, datetime, time, timedelta

from companion.cognition.base import EvidenceRef
from companion.core.language import HAN

from . import english_dates
from .models import MemoryCandidate

WEEKDAYS = "一二三四五六日"
NUM = r"(?:[0-9]{1,2}|[零一二两三四五六七八九十]{1,3})"
DAY = rf"(?:大后天|后天|明天|今天|(?:下下|下个?|本|这个?)?(?:周|星期|礼拜)[一二三四五六日天1-7]|(?:[0-9]{{4}}年)?{NUM}月{NUM}[日号])"
DAY_SEARCH = re.compile(DAY)
CLOCK = r"(?:早上|上午|中午|下午|晚上|傍晚)?(?:[零一二两三四五六七八九十\d]{1,3}点(?:半|[一二三四五六七八九十\d]{1,3}分)?)?"
EDGE = " \t\n，,。.!！?？、：:"
SAVE = re.compile(
    r"(?:请(?:你)?|麻烦你)?(?:你(?:能不能|能|可以)|能不能|可以)?(?:帮我|替我)?(?:记住|记下来|记一下|记下)"
)
REFER = re.compile(r"(?:刚才(?:说的)?|这|那)?(?:个|件)?(?:事情|事|安排)?(?:吗|么|吧|好吗|可以吗)?")
PRESENTATION = {"演讲", "讲演", "presentation"}
FILLER = re.compile(r"(?:thank you|thanks|okay|ok|嗯+|对|好(?:的)?|谢谢(?:你)?)", re.IGNORECASE)
# Accept only complete, affirmative statements of an ordinary activity. No classifier
# supplies missing subjects, events or qualifiers. Unrecognized wording can be clarified.
ACTIVITY = (
    r"(?:做|作|参加|去|有|上一?节?|考|交|准备|进行|打|做完)?(?:一个|一次|一场|个|一份|一项)?"
    r"(?:(?:英语|中文|语文|数学|物理|化学|生物|历史|地理|外语|期末|期中|校队|班级|"
    r"足球|篮球|排球|羽毛球|钢琴|舞蹈|合唱|社团|学术|小组|课堂|毕业|模拟|演讲|"
    r"项目|读书|机器人|编程|科学|运动|开放日){0,3})"
    r"(?:presentation|演讲|讲演|汇报|报告|展示|答辩|比赛|联赛|训练|排练|考试|测验|测试|"
    r"作业|上课|开会|班会|面试|研学|旅行|春游|秋游|看电影|图书馆|音乐会|运动会|课)"
)
# Ordinary outings with an explicit venue and activity, e.g. 去美术馆看画展.
OUTING = r"去[\u4e00-\u9fff]{1,7}(?:馆|中心|公园)(?:看[\u4e00-\u9fff]{0,5}展(?:览)?|听(?:音乐会|讲座)|参加(?:活动|比赛))"
ACTIVITY = rf"(?:{ACTIVITY}|{OUTING})"
PLAN = re.compile(
    rf"(?:我(?:的安排是)?\s*)?(?P<day>{DAY})\s*(?:我)?(?P<clock>{CLOCK})"
    rf"(?:就)?(?:打算|计划|需要|要|会|得)?\s*(?P<action>{ACTIVITY})\s*(?:了)?",
    re.IGNORECASE,
)
PLAN_DATE_LAST = re.compile(
    rf"(?:我(?:的|要)?)?(?P<action>{ACTIVITY})(?:定在|安排在|排在|是在|在)(?P<day>{DAY})(?P<clock>{CLOCK})",
    re.IGNORECASE,
)
INDIRECT_QUERY = re.compile(
    rf"(?:我(?:之前|上次|刚才)?(?:提过|说过)|你(?:还)?记得)?(?:我)?(?P<day>{DAY})(?:那天)?"
    r"(?:我)?(?:有(?:件|个)?|安排了|要做|要参加)(?:什么|啥)(?:事(?:情)?|活动|安排|计划)?(?:来着|呢|啊|吗)?"
)
FEELING = re.compile(
    r"我(?:现在)?(?:压力(?:特别|很|挺|有点)?大|(?:特别|很|挺|有点)?紧张)(?:[，,]\s*因为)?"
)
CHANGE = re.compile(
    rf"(?:更正一下[，,]?|其实|我的)?(?:(?P<old>{DAY})的?)?(?P<target>{ACTIVITY}|这个安排|安排|这件事)?"
    rf"(?:已经)?(?:改到|改成|改在|推迟到|提前到|延期到)(?P<day>{DAY})(?P<clock>{CLOCK})(?:了)?",
    re.IGNORECASE,
)
CANCEL = re.compile(
    rf"(?:我的?)?(?:(?P<old>{DAY})的?)?(?P<target>{ACTIVITY}|这个安排|安排|这件事)?(?:已经)?取消了",
    re.IGNORECASE,
)
DATE_CHANGE = re.compile(
    rf"(?:不是|不是在)(?P<old>{DAY})[，, ]*(?:而?是|改到)(?P<day>{DAY})(?P<clock>{CLOCK})(?:了)?"
)
NEGATED_PLAN = re.compile(
    rf"(?:我)?(?P<old>{DAY})(?:我)?(?:不用|不再|不去)(?P<target>{ACTIVITY})了", re.IGNORECASE
)
QUESTION = re.compile(
    rf"(?:那|对了[，,]?)?(?:你(?:还)?(?:记不记得|记得|知道|记得吗)|还记得|记不记得|帮我(?:想想|查一下))?[，, ]*"
    rf"(?:我(?:之前|刚才)?说过(?:的)?)?"
    rf"(?:我(?:在)?)?(?P<day>{DAY})(?:我|那天)?(?:原本|本来)?"
    r"(?:都)?(?:要|是要|需要|准备|计划|该|会|有|有什么|还有什么)?(?:去)?"
    r"(?:干什么|做什么(?:事(?:情)?)?|干啥|做啥|干嘛|做些什么|什么事(?:情)?|什么安排|安排(?:了什么)?|安排是什么)"
    r"(?:的)?(?:来着)?(?:吗|呢|呀|啊)?",
)
CLARIFY = "我还没记下。你想让我记住哪一天、要做什么？"
WRITE_FAILED = "这次没能保存这个安排，你可以再跟我说一次。"


def number(token):
    if token.isascii() and token.isdecimal():
        return int(token)
    digits = "零一二三四五六七八九"
    token = token.replace("两", "二")
    if len(token) == 1 and token in digits:
        return digits.index(token)
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", token):
        tens, units = token.split("十")
        return (digits.index(tens) if tens else 1) * 10 + (digits.index(units) if units else 0)
    return -1


def valid_clock(clock):
    if m := re.search(r"(\d{1,2})[:：](\d{2})$", clock):
        return int(m[1]) < 24 and int(m[2]) < 60
    if "点" not in clock:
        return True
    hour, _, minute = re.sub("^(早上|上午|中午|下午|晚上|傍晚|凌晨)", "", clock).partition("点")
    return 0 <= number(hour) < 24 and (minute in ("", "半") or 0 <= number(minute[:-1]) < 60)


def calendar_day(token, today):
    offsets = {"今天": 0, "明天": 1, "后天": 2, "大后天": 3}
    if token in offsets:
        return today + timedelta(days=offsets[token])
    if "月" in token:
        parts = [number(part) for part in re.split("[年月日号]", token) if part]
        try:
            return date(*(parts if len(parts) == 3 else [today.year, *parts]))
        except ValueError:
            return None
    last = token[-1]
    weekday = int(last) - 1 if last in "1234567" else WEEKDAYS.index(last.replace("天", "日"))
    delta = weekday - today.weekday()
    if token.startswith("下"):
        delta += 14 if token.startswith("下下") else 7
    elif not token.startswith(("本", "这")):
        delta %= 7
    return today + timedelta(days=delta)


def spoken_plan(text):
    """Ignore pauses only if the entire remaining clause is an affirmative plan."""
    clause = text.strip(EDGE)
    feeling = re.search(r"[，,。]\s*(?:" + FEELING.pattern + r")$", clause)
    if feeling:
        clause = clause[: feeling.start()]
    spoken = re.sub(r"[，,\s]+", "", clause)
    return PLAN.fullmatch(spoken) or PLAN_DATE_LAST.fullmatch(spoken)


def asked_day(text, today):
    spoken = re.sub(r"[，,\s]+", "", text.strip(EDGE))
    match = QUESTION.fullmatch(spoken) or INDIRECT_QUERY.fullmatch(spoken)
    return calendar_day(match["day"], today) if match else english_dates.question_day(text, today)


def label(day):
    return f"{day.month}月{day.day}日（周{WEEKDAYS[day.weekday()]}）"


def explicit_item(item):
    return (
        item.kind == "episodic_event"
        and item.scope == "until_time"
        and item.event_time is not None
        and re.fullmatch(r"schedule:[0-9]+", item.key) is not None
    )


def request(text):
    """Inline content, an empty anaphoric request, or None for ordinary dialogue."""
    original = text
    is_question = text.rstrip().endswith(("？", "?"))
    text = re.sub(r"^(?:嗯|对|好的)[，, ]+", "", text.strip(EDGE))
    if re.fullmatch(
        r"(?:这件事|这事)(?:请)?(?:帮我|替我)留个印象(?:[，,](?:下回|下次)我(?:会|还要|想)问你)?",
        text,
    ):
        return ""
    desire = re.fullmatch(r"我(?:希望|想让)你(?:以后|下次)?也?记得(.+)", text)
    if desire:
        return desire[1]
    for match in SAVE.finditer(text):
        before = text[: match.start()].strip(EDGE)
        after = text[match.end() :].strip(EDGE)
        if before and not REFER.fullmatch(after):
            continue
        if before and text[match.start() - 1] not in EDGE:
            continue
        if REFER.fullmatch(after):
            return before
        if not before:
            if is_question:
                if after.endswith(("好吗", "可以吗")):
                    return after.removesuffix("好吗").removesuffix("可以吗")
                if after.endswith("吗") and re.search("能|可以", match.group()):
                    return after[:-1]
                return text  # A question about the event is not a confirmed statement.
            return after
    return english_dates.english_request(original)


def evidence(row, claim, quote=None):
    return EvidenceRef(
        kind="user_turn", id=row["id"], claim=claim, quote=quote or row["text"][:300]
    )


CLARIFY_EN = "I haven't saved that yet. What day is it, and what do you have planned?"


def clarification(state):
    return CLARIFY_EN if state.reply_language == "en" else CLARIFY


class ScheduleControls:
    def __init__(self, memory):
        self.memory = memory
        self.store = memory.store

    def rows(self, state, turn_id):
        return self.store.query(
            "SELECT id,text,created_at FROM turns WHERE session_id=? AND user_key=? "
            "AND role='user' AND id<=? AND id>COALESCE((SELECT MAX(id) FROM turns WHERE session_id=? "
            "AND id<? AND input_kind='asr_repeat'),0) ORDER BY id DESC LIMIT 5",
            (state.session_id, state.user_key, turn_id, state.session_id, turn_id),
        )

    def timestamp(self, row):
        return datetime.fromisoformat(row["created_at"]).astimezone(self.memory.timezone)

    def asked_for_details(self, row, state):
        return bool(
            row
            and self.store.query(
                "SELECT 1 FROM outputs WHERE session_id=? AND turn_id=? AND status IN ('started','completed') "
                "AND json_extract(data,'$.purpose')='memory' AND json_extract(data,'$.text') IN (?,?)",
                (state.session_id, row["id"], CLARIFY, CLARIFY_EN),
            )
        )

    def previous(self, rows):
        for row in rows[1:]:
            if self.timestamp(rows[0]) - self.timestamp(row) > timedelta(minutes=3):
                break
            if not FILLER.fullmatch(row["text"].strip(EDGE)):
                return row
        return None

    def apply(self, state, text, turn_id, *, answering_repeat=False):
        content = request(text)
        change = CHANGE.fullmatch(text.strip(EDGE)) or DATE_CHANGE.fullmatch(text.strip(EDGE))
        cancel = CANCEL.fullmatch(text.strip(EDGE)) or NEGATED_PLAN.fullmatch(text.strip(EDGE))
        if (change or cancel or content is None) and text.rstrip().endswith(("？", "?")):
            return None
        if (
            content is None
            and not change
            and not cancel
            and not (spoken_plan(text) or english_dates.event(text.strip(EDGE)))
        ):
            return None
        rows = self.rows(state, turn_id)
        if not rows or rows[0]["id"] != turn_id or rows[0]["text"] != text:
            raise ValueError("Schedule control must match an actual user input")
        current = rows[0]
        if change or cancel:
            return self.update(state, rows, change or cancel, bool(cancel))
        permission = current
        if content is None and answering_repeat:
            # The prompt explicitly asked what to save. Bind the complete restatement,
            # never the disputed transcript or a bare "yes".
            content = text
        if content is None:
            previous = self.previous(rows)
            if not self.asked_for_details(previous, state):
                event = english_dates.event(text)
                if event and event.clock is not None:
                    return self.save_english(
                        state, current, current, current, event, refinement=True
                    )
                return None
            permission, content = previous, text
        source = current if content else self.previous(rows)
        if not source:
            return clarification(state)
        statement = (content or source["text"]).strip(" \t\n，,。.!！")
        en_plan = english_dates.event(statement)
        if en_plan:
            return self.save_english(state, current, source, permission, en_plan)
        plan = spoken_plan(statement)
        if (
            not plan
            and source == current
            and not DAY_SEARCH.search(statement)
            and not re.search(r"\b" + english_dates.DAY + r"\b", statement, re.IGNORECASE)
            and not REFER.fullmatch(statement)
        ):
            # Leave names, preferences and boundaries to their existing handlers.
            return None
        if not plan or not valid_clock(plan["clock"]):
            return clarification(state)
        day = calendar_day(plan["day"], self.timestamp(source).date())
        if not day or day == date.max or day < self.timestamp(current).date():
            return clarification(state)
        refs = [evidence(source, "用户原话中的日期和活动", statement[:300])]
        if source["id"] != permission["id"]:
            refs.append(evidence(permission, "明确要求记住安排"))
        action = (plan["clock"] + plan["action"]).strip()
        return self.save(state, current, day, action, refs, f"schedule:{source['id']}")

    def save_english(self, state, current, source, permission, event, *, refinement=False):
        day = english_dates.resolve(event.day, self.timestamp(source).date())
        if day < self.timestamp(current).date():
            return clarification(state)
        action = event.action
        key = f"schedule:{source['id']}"
        refs = [evidence(source, "User stated the dated activity", event.quote)]
        if source["id"] != permission["id"]:
            refs.append(evidence(permission, "Explicit request to remember"))
        previous = None
        if refinement:
            # A time-only elaboration can complete an already saved, untimed plan.
            # Ordinary statements alone do not grant permission to create a new plan.
            matches = [
                item
                for item in self.store.memory_items(state.user_key)
                if explicit_item(item)
                and item.status == "active"
                and item.event_time.astimezone(self.memory.timezone).date() == day
                and item.value.casefold() == action.casefold()
                and item.source_cursor < current["id"]
            ]
            if len(matches) != 1:
                return None
            previous = matches[0]
            key = previous.key
            refs.append(
                EvidenceRef(
                    kind="memory",
                    id=previous.memory_id,
                    claim="Previously saved plan",
                    quote=previous.value,
                )
            )
        if event.clock is not None:
            action += " at " + event.clock.strftime("%I:%M %p").lstrip("0")
        return self.save(state, current, day, action, refs, key, previous, clock=event.clock)

    def recall(self, text, bundle, state, turn_id):
        question = english_dates.time_question(text)
        if question and state.reply_language == "en":
            today = self.memory.clock().astimezone(self.memory.timezone).date()
            want_day = english_dates.resolve(question["day"], today) if question["day"] else None
            activity = question["activity"]
            plans = [
                m
                for m in bundle.items
                if explicit_item(m)
                and re.search(
                    r"\b" + re.escape(activity) + r"\b", m.value.split(" at ")[0], re.IGNORECASE
                )
                and (
                    not want_day or m.event_time.astimezone(self.memory.timezone).date() == want_day
                )
            ]
            if len(plans) == 1:
                item = plans[0]
                day = english_dates.day_label(
                    item.event_time.astimezone(self.memory.timezone).date()
                )
                _, sep, clock = item.value.partition(" at ")
                if sep:
                    return f"Your {activity} is on {day} at {clock}."
                return f"You said your {activity} is on {day}. I don't have a time saved."
            if len(plans) > 1:
                return f"Which date did you mean for your {activity}?"
        day = asked_day(text, self.memory.clock().astimezone(self.memory.timezone).date())
        if not day:
            if QUESTION.fullmatch(text.strip(EDGE)):
                return (
                    "Which date did you mean?"
                    if state.reply_language == "en"
                    else "你说的是几月几日？"
                )
            return None
        plans = list(
            dict.fromkeys(
                m.value
                for m in bundle.items
                if explicit_item(m) and m.event_time.astimezone(self.memory.timezone).date() == day
            )
        )
        if plans:
            if state.reply_language == "en":
                if any(HAN.search(action) for action in plans):
                    # The current policy includes exactly these dated records. Let the
                    # English talker translate the sourced activity for this reply.
                    return None
                activities = [
                    re.sub(r"^my ", "your ", action, flags=re.IGNORECASE) for action in plans
                ]
                return f"You told me you have {' and '.join(activities)} on {english_dates.day_label(day)}."
            return f"你告诉过我，{label(day)}要{'，还有'.join(plans)}。"
        # The normal dialogue path can also use a grounded episode or a plan the
        # user just mentioned in this session, even without a request to save it.
        if any(
            m.kind == "episodic_event"
            and m.event_time
            and m.event_time.astimezone(self.memory.timezone).date() == day
            for m in bundle.items
        ):
            return None
        if bundle.boundaries:
            if state.reply_language == "en":
                return f"I don't have a plan I can share for {english_dates.day_label(day)}."
            return f"我这里没有可以提起的{label(day)}安排。"
        for row in self.rows(state, turn_id)[1:]:
            if self.store.query(
                "SELECT 1 FROM memory_sources s JOIN memory_items m ON m.memory_id=s.memory_id "
                "WHERE m.user_key=? AND m.key LIKE 'schedule:%' AND s.source_type='user_turn' AND s.source_id=?",
                (state.user_key, str(row["id"])),
            ):
                continue
            plan = spoken_plan(row["text"])
            en_plan = english_dates.event(row["text"].strip(EDGE))
            if en_plan and english_dates.resolve(en_plan.day, self.timestamp(row).date()) == day:
                return None
            if plan and calendar_day(plan["day"], self.timestamp(row).date()) == day:
                return None
        if state.reply_language == "en":
            return f"I don't have a plan saved for {english_dates.day_label(day)}."
        return f"我这里没有记下{label(day)}的安排。"

    def update(self, state, rows, match, cancelled):
        from .service import applicable

        today = self.timestamp(rows[0]).date()
        items = [
            m
            for m in self.store.memory_items(state.user_key)
            if explicit_item(m) and applicable(m, state, self.memory.clock())
        ]
        if not items:
            return None
        if match["old"]:
            old = calendar_day(match["old"], today)
            items = [
                m for m in items if m.event_time.astimezone(self.memory.timezone).date() == old
            ]
        target = match.groupdict().get("target")
        if target and target not in ("这个安排", "安排", "这件事"):
            names = {target.casefold()}
            if target.casefold() in PRESENTATION:
                names.update(PRESENTATION)
            items = [m for m in items if any(name in m.value.casefold() for name in names)]
        elif not match["old"] or match.re is DATE_CHANGE:
            previous = self.previous(rows)
            if previous:
                recent = asked_day(previous["text"], self.timestamp(previous).date())
                items = [
                    m
                    for m in items
                    if any(r.kind == "user_turn" and r.id == previous["id"] for r in m.source_refs)
                    or (recent and m.event_time.astimezone(self.memory.timezone).date() == recent)
                ]
            else:
                items = []
        if len(items) != 1:
            return (
                "Which plan and date did you mean?"
                if state.reply_language == "en"
                else "你要改的是哪一天的哪项安排？"
            )
        item = items[0]
        if cancelled:
            with self.store.transaction() as db:
                self.store.set_memory_status(db, item, "invalidated")
                db.execute(
                    "INSERT INTO memory_corrections VALUES (?,?,?,?) ON CONFLICT(user_key,kind,key) "
                    "DO UPDATE SET source_turn_id=MAX(source_turn_id,excluded.source_turn_id)",
                    (state.user_key, item.kind, item.key, rows[0]["id"]),
                )
                db.execute(
                    "UPDATE user_revisions SET memory_revision=memory_revision+1 WHERE user_key=?",
                    (state.user_key,),
                )
            if state.reply_language == "en":
                return "I’ve removed that plan from your schedule."
            return f"好，已取消之前记下的{item.value}。"
        day = calendar_day(match["day"], today)
        if not day or day == date.max or day < today or not valid_clock(match["clock"]):
            return clarification(state)
        action = re.sub(rf"^{CLOCK}", "", item.value)
        refs = [
            EvidenceRef(
                kind="memory", id=item.memory_id, claim="用户先前保存的活动", quote=item.value
            ),
            evidence(rows[0], "用户明确更改安排"),
        ]
        return self.save(state, rows[0], day, match["clock"] + action, refs, item.key, item)

    def save(self, state, current, day, action, refs, key, previous=None, *, clock=None):
        start = datetime.combine(day, clock or time.min, self.memory.timezone)
        expiry = datetime.combine(day + timedelta(days=1), time.min, self.memory.timezone)
        if expiry <= self.memory.clock():
            return clarification(state)
        candidate = MemoryCandidate(
            kind="episodic_event",
            key=key,
            value=action,
            scope="until_time",
            event_time=start,
            valid_from=self.timestamp(current),
            expires_at=expiry,
            source_refs=tuple(refs),
            supersedes_id=previous.memory_id if previous else None,
            expected_version=previous.version if previous else None,
        )
        (result,) = self.memory.commit((candidate,), state, current["id"])
        if result.startswith(("accepted:", "duplicate:")):
            if state.reply_language == "en":
                description = (
                    "your plan"
                    if HAN.search(action)
                    else re.sub(r"^my ", "your ", action, flags=re.IGNORECASE)
                )
                return f"I've saved {description} for {english_dates.day_label(day)}."
            return f"记住了，{label(day)}{action}。"
        return (
            "I couldn't save that plan this time." if state.reply_language == "en" else WRITE_FAILED
        )
