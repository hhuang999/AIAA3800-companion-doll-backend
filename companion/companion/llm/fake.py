"""Deterministic test double. Its assessments are fixtures, not model evaluation."""

import json
import re
import threading
import time
from collections import deque
from collections.abc import Iterator
from pathlib import Path

import yaml
from pydantic import BaseModel

from companion.core.emotion import parse_contextual_emotions, parse_subtext_cues
from companion.core.models import RiskResult
from companion.core.nlu import matches_transition


class FakeLLM:
    def __init__(
        self,
        streams: list[str | Exception] | None = None,
        risks: list[RiskResult | Exception] | None = None,
        roles: dict[str, list] | None = None,
    ) -> None:
        self.streams = deque(streams or [])
        self.risks = deque(risks or [])
        self.calls: list[str] = []
        self.lock = threading.Lock()
        self.pressure = "academic"
        self.exercise_id: str | None = None
        self.risk_release: threading.Event | None = None
        self.reasoner_release: threading.Event | None = None
        self.roles = {name: deque(values) for name, values in (roles or {}).items()}
        self.role_releases = {}
        self.role_started = {}
        self.requests = []
        config_dir = Path(__file__).parents[1] / "config"
        self.content = yaml.safe_load((config_dir / "fake.yaml").read_text(encoding="utf-8"))
        self.stages = yaml.safe_load((config_dir / "stages.yaml").read_text(encoding="utf-8"))

    def stream_chat(
        self,
        model: str,
        messages: list[dict],
        cancel: threading.Event,
        deadline: float,
        **params: object,
    ) -> Iterator[str]:
        with self.lock:
            self.calls.append("talker")
            value = self.streams.popleft() if self.streams else None
        if isinstance(value, Exception):
            raise value
        if value is None:
            sys_prompt = messages[0]["content"]
            directive_match = re.search(
                r"\bdirective=(action_offer|exercise_offer|offer_expired)\b", sys_prompt
            )
            directive = directive_match.group(1) if directive_match else None
            zero_q = bool(
                re.search(
                    r"最多\s*0\s*个问题|at\s+most\s+0\s+question|question_budget=0",
                    sys_prompt,
                    re.IGNORECASE,
                )
            )
            is_en = (
                "Turn control:" in sys_prompt
                or "Respond in English" in sys_prompt
                or "lang=en" in sys_prompt
            )
            label = re.search(r"state=([^;\s]+);card=([^;。\s]+)", sys_prompt)
            stage, card = label.groups() if label else ("explore", "-")
            if directive == "action_offer":
                if is_en:
                    value = (
                        "If you want, we can pick one small piece to look at together—no pressure at all."
                        if zero_q
                        else "Would you like to pick one small piece to look at together? Totally fine if you just want to talk."
                    )
                else:
                    value = (
                        "如果你想的话，我们可以先挑眼下一小处一起看看，不想找办法也没关系。"
                        if zero_q
                        else self.stages.get("templates", {}).get(
                            "action_offer", "愿意先挑眼下一小处一起看看吗？不想找办法也没关系。"
                        )
                    )
            elif directive == "exercise_offer":
                if is_en:
                    value = (
                        "If you want, we can try a half-minute calming pause—you can stop anytime."
                        if zero_q
                        else "Want to try a half-minute calming pause? You can stop anytime."
                    )
                else:
                    value = (
                        "如果你想的话，我们可以花半分钟做一段小放松，随时都可以停。"
                        if zero_q
                        else self.stages.get("templates", {}).get(
                            "exercise_offer", "愿意花半分钟做一段小放松吗？随时都可以停。"
                        )
                    )
            elif directive == "offer_expired":
                value = (
                    "No problem at all—no rush on tips, let's just stay with what you're feeling."
                    if is_en
                    else self.stages.get("templates", {}).get(
                        "offer_expired", "没关系，我们先不急着找办法，接着说你的感受就好。"
                    )
                )
            else:
                value = self.content["replies"][stage]
                if stage == "action" and card in self.content.get("strategy_replies", {}):
                    step = re.search(
                        r"(?:只做第\s*(\d+)\s*步|\bstep=(\d+)\b|\bstep\s+(\d+)\b)",
                        sys_prompt,
                        re.IGNORECASE,
                    )
                    step_num = next((int(g) for g in step.groups() if g), 1) if step else 1
                    index = max(0, step_num - 1)
                    replies = self.content["strategy_replies"][card]
                    value = replies[min(index, len(replies) - 1)]
        for index in range(0, len(value), 3):
            if cancel.is_set():
                return
            yield value[index : index + 3]

    def complete_json(
        self,
        model: str,
        messages: list[dict],
        schema: type[BaseModel],
        deadline: float,
        **params: object,
    ) -> BaseModel:
        from companion.cognition.models import (
            Consolidation,
            DeltaResult,
            GroundingReview,
            PlanCandidate,
            ReviewBrief,
            ReviewResult,
            SituationAssessment,
        )

        role = {
            SituationAssessment: "analysis",
            ReviewBrief: "brief",
            PlanCandidate: "planner",
            ReviewResult: "critic",
            DeltaResult: "delta",
            Consolidation: "memory",
            GroundingReview: "memory",
        }.get(schema)
        if role:
            payload = json.loads(messages[1]["content"])
            if schema is Consolidation and payload.get("kind") == "end_consolidation":
                role = "end"
            return self._role(role, payload, schema, deadline, params)
        if schema is not RiskResult:
            raise ValueError(f"Unsupported schema in FakeLLM: {schema.__name__}")
        with self.lock:
            self.calls.append("risk")
            value = self.risks.popleft() if self.risks else None
        if self.risk_release is not None and not self.risk_release.wait(
            max(0, deadline - time.monotonic())
        ):
            raise TimeoutError("Fake model deadline exceeded")
        if isinstance(value, Exception):
            raise value
        if value is not None:
            return schema.model_validate(value)
        return RiskResult(source="model")

    def _role(self, role, payload, schema, deadline, params):
        from companion.cognition.base import EvidenceRef
        from companion.cognition.models import Usage

        with self.lock:
            self.calls.append(role)
            self.requests.append({"role": role, "payload": payload})
            queue = self.roles.get(role)
            value = queue.popleft() if queue else None
            self.role_started.setdefault(role, threading.Event()).set()
        release = self.role_releases.get(role, self.reasoner_release)
        if release and not release.wait(max(0, deadline - time.monotonic())):
            raise TimeoutError("Fake role deadline exceeded")
        if isinstance(value, Exception):
            raise value
        if callable(value):
            value = value(payload)
        if value is None:
            turns = [r for r in payload.get("history", []) if r["role"] == "user"]
            latest = turns[-1] if turns else None
            ref = (
                EvidenceRef(
                    kind="user_turn",
                    id=latest["id"],
                    claim="合成用户表达",
                    quote=latest["text"][:100],
                ).model_dump()
                if latest
                else None
            )
            if payload.get("phase") == "grounding":
                value = {
                    "decisions": [
                        {
                            "kind": claim["kind"],
                            "index": claim["index"],
                            "verdict": "entailed",
                            "memory_type": "profile" if claim["kind"] == "memory" else None,
                            "reason": "合成校验夹具",
                        }
                        for claim in payload["claims"]
                    ]
                }
            elif role == "analysis":
                wants_help = bool(
                    self.exercise_id
                    or any(
                        matches_transition("ask", t["text"])
                        and not matches_transition("refuse", t["text"])
                        for t in turns
                    )
                )
                cues = (
                    list(
                        parse_subtext_cues(
                            latest["text"], parse_contextual_emotions(latest["text"])
                        )
                    )
                    if latest
                    else []
                )
                value = {
                    "facts": [{"statement": latest["text"][:240], "evidence": [ref]}]
                    if ref
                    else [],
                    "expressed_need": "solve" if wants_help else "listen",
                    "topic_summary": latest["text"][:240] if latest else "",
                    "pressure_types": [self.pressure],
                    "pathway_signals": ["rumination"],
                    "readiness": "medium",
                    "support_constraints": ["bedtime"] if self.exercise_id == "bedtime" else [],
                    "subtext": (
                        "表面求助之余更需要稳住心神再决定节奏"
                        if wants_help
                        else "想先被认真听见再决定要不要行动"
                    )
                    if latest
                    else "",
                    "subtext_cues": cues,
                    "emotion_trajectory": "stuck" if len(turns) >= 2 else "initial",
                }
            elif role == "brief":
                value = {
                    "concerns": [{"statement": "尊重原话与明确许可", "evidence": [ref]}]
                    if ref
                    else [],
                    "unspoken_need": "先被理解当下有多消耗，不急着被指正",
                    "anti_annoyance_cues": ["别说教或下结论", "没同意前不硬塞任务"],
                }
            elif role == "planner":
                exercise = next(
                    (
                        item
                        for item in payload.get("exercises", [])
                        if item["id"] == self.exercise_id
                    ),
                    None,
                )
                wants_help = payload["analysis"]["expressed_need"] == "solve"
                from companion.cognition.policy import effective_boundaries, no_advice_blocks_text
                from companion.memory.models import MemoryBundle, MemoryItem

                history_order = {
                    row["text"][:500]: idx
                    for idx, row in enumerate(payload.get("history", []))
                    if row.get("role") == "user"
                }
                boundary_items = tuple(
                    MemoryItem.model_validate(
                        {
                            "user_key": "fake",
                            "source_cursor": history_order.get(m.get("value", ""), idx),
                            "source_refs": [
                                {"kind": "user_turn", "id": "1", "claim": "fixture boundary"}
                            ],
                            **m,
                        }
                    )
                    for idx, m in enumerate(payload["memory"])
                    if m.get("kind") == "interaction_boundary"
                )
                latest_text = latest["text"] if latest else ""
                boundary = any(
                    b.boundary_rule == "no_advice" and no_advice_blocks_text(b.target, latest_text)
                    for b in effective_boundaries(MemoryBundle(boundaries=boundary_items))
                )
                action = (
                    payload["kind"] == "deliberation"
                    and wants_help
                    and not boundary
                    and (bool(payload.get("cards")) or exercise is not None)
                )
                value = {
                    "objective": "invite_exercise"
                    if action and exercise
                    else "invite_action"
                    if action
                    else "listen",
                    "understanding": "先理解当前感受，尊重边界。",
                    "evidence": [ref],
                    "response_guidance": ["承接当前感受，不重复被拒绝的建议。"],
                    "micro_brief": {
                        "grounding_anchor": latest_text[:80] if latest_text else "当前感受",
                        "empathy_angle": "先承接这份紧绷和消耗，不急于下判断",
                        "tailored_step": "征得同意后只拆眼前最轻的一步" if action else "",
                        "pacing_cue": "短句慢节奏，1-2句",
                        "anti_annoyance_guard": "不说教、不贴标签、不强推任务",
                    },
                    "candidate_actions": [
                        {
                            "action_id": exercise["id"] if exercise else payload["cards"][0]["id"],
                            "kind": "exercise" if exercise else "card",
                            "evidence": [ref],
                            "requires_permission": True,
                            "when_met": True,
                            "exclusions_present": False,
                        }
                    ]
                    if action
                    else [],
                }
            elif role == "critic":
                value = {
                    "candidate_id": payload["candidate_id"],
                    "candidate_version": payload["candidate_version"],
                    "verdict": "approve",
                }
            elif role == "delta":
                r = payload["new_turns"][-1]
                value = {
                    "verdict": "compatible",
                    "reason": "合成兼容延续",
                    "evidence": [{"kind": "user_turn", "id": r["id"], "claim": "新增原话"}],
                }
            else:
                value = {
                    "summary_evidence": [ref] if role == "end" and ref else [],
                    "memory_candidates": [],
                }
        result = schema.model_validate(value)
        if params.get("usage_callback"):
            params["usage_callback"](Usage(input_tokens=100, output_tokens=100, source="estimated"))
        return result
