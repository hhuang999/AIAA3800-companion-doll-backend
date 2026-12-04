"""Finite role calls with independent contexts, shared budgets and observable usage."""

import hashlib
import json
import threading
import time

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from openai import APITimeoutError
from pydantic import ValidationError

from companion.core.nlu import detect_language
from companion.memory.service import estimate_tokens

from .base import utcnow
from .models import Usage


class EvidenceValidationError(ValueError):
    """A typed result cites evidence outside the frozen job input."""


class Agents:
    def __init__(self, config, store, llm):
        self.config, self.store, self.llm = config, store, llm
        self.slots = threading.BoundedSemaphore(config.settings.cognition.model_workers)
        self.templates = Environment(
            loader=FileSystemLoader(config.directory / "prompts"),
            undefined=StrictUndefined,
            autoescape=False,
        )

    def call(self, job, role, schema, payload, budget, *, candidate_version=None, validate=None):
        config = self.config.settings.cognition
        model = (
            config.critic_model
            if payload.get("phase") == "grounding"
            else getattr(config, f"{role}_model")
        )
        output_limit = {
            "analysis": 900,
            "brief": 350,
            "planner": 900,
            "critic": 650,
            "delta": 350,
            "memory": 1800,
            "end": 1800,
        }[role]
        if payload.get("phase") == "grounding":
            output_limit = min(output_limit, 800)
        role_schema = compact_schema(schema.model_json_schema())
        if role == "analysis":
            # Keep the persisted contract backward compatible. Online assessment
            # does routing; explicit boundaries and dedicated consolidation own memory.
            for field in ("memory_candidates", "boundary_candidates"):
                role_schema["properties"].pop(field, None)
            role_schema = reachable_schema(role_schema)
        sources = {
            "user_turn": [row["id"] for row in payload.get("history", []) if row["role"] == "user"]
            + [row["id"] for row in payload.get("new_turns", [])],
            "memory": [item["memory_id"] for item in payload.get("memory", [])],
            "interaction_event": [item["event_id"] for item in payload.get("feedback", [])],
        }
        reference = role_schema.get("$defs", {}).get("EvidenceRef")
        if reference and any(sources.values()):
            reference["properties"]["kind"] = {
                "enum": [kind for kind, ids in sources.items() if ids]
            }
            reference["properties"]["id"] = {
                "enum": [identifier for ids in sources.values() for identifier in ids]
            }
        if role == "analysis":
            # Routing fields are optional for persisted legacy records, but every new
            # assessment must actually classify them rather than omit all defaults.
            role_schema["required"] = list(
                dict.fromkeys(
                    [
                        *role_schema.get("required", []),
                        "expressed_need",
                        "pressure_types",
                        "pathway_signals",
                        "emotion_intensity",
                        "readiness",
                        "support_constraints",
                    ]
                )
            )
        history_rows = payload.get("history") or []
        new_turn_rows = payload.get("new_turns") or []
        latest_text = ""
        if new_turn_rows:
            latest_text = str(new_turn_rows[-1].get("text", ""))
        else:
            for row in reversed(history_rows):
                if row.get("role") == "user":
                    latest_text = str(row.get("text", ""))
                    break
        lang = detect_language(
            latest_text,
            history=history_rows,
            fallback=self.config.settings.runtime.language,
        )
        prompt = self.templates.get_template(f"{role}.j2").render(
            phase=payload.get("phase", "extract"),
            schema=terse_schema(role_schema),
            lang=lang,
        )
        if lang == "en":
            preamble = (
                "Return only a valid JSON object matching the schema; omit optional fields unless needed.\n"
                "Every EvidenceRef must include kind, id (from the input), and a concise claim; keep scalar enums as single strings, array fields as JSON arrays, and any timestamps in timezone-aware ISO format."
            )
        else:
            preamble = (
                "只输出严格符合 schema 的紧凑 JSON 对象，无必要不填可选字段。\n"
                "每条 EvidenceRef 须填写输入中存在的 kind、id 与简短 claim；标量枚举保持单个字符串，数组字段保持 JSON 数组，时间须为带时区 ISO 格式。"
            )
        messages = [
            {
                "role": "system",
                "content": f"{preamble}\n{prompt}",
            },
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        for attempt in range(1, 3):
            budget.check()
            if not self.slots.acquire(timeout=max(0, budget.deadline - time.monotonic())):
                raise TimeoutError("Background model slot deadline exceeded")
            start = time.monotonic()
            timestamp = utcnow().isoformat()
            estimated_input = estimate_tokens(messages)
            usage = Usage(
                input_tokens=estimated_input, output_tokens=output_limit, source="estimated"
            )
            reserved = False
            reserved_output = output_limit
            usage_values = []
            error = None
            result = None
            status = "failed"
            try:
                reserved_output = budget.reserve(
                    estimated_input, output_limit, repair=attempt > 1, allow_partial=True
                )
                usage = usage.model_copy(update={"output_tokens": reserved_output})
                reserved = True
                result = self.llm.complete_json(
                    model,
                    messages,
                    schema,
                    budget.deadline,
                    temperature=0 if payload.get("phase") == "grounding" else 0.2,
                    max_tokens=reserved_output,
                    usage_callback=usage_values.append,
                )
                budget.check()
                if validate is not None:
                    try:
                        validate(result)
                    except ValueError as exc:
                        raise EvidenceValidationError(str(exc)) from exc
                status = "completed"
            except (ValidationError, json.JSONDecodeError, EvidenceValidationError) as exc:
                error = type(exc).__name__ + ":" + str(exc)[:600]
                status = "schema_error"
                if attempt == 2:
                    raise
                messages.append(
                    {
                        "role": "user",
                        "content": "Return valid JSON matching the schema; omit unsupported fields. "
                        + str(exc)[:300],
                    }
                )
            except BaseException as exc:
                error = type(exc).__name__
                status = (
                    "timed_out"
                    if isinstance(exc, (TimeoutError, APITimeoutError))
                    else "cancelled"
                    if budget.cancel.is_set()
                    else "failed"
                )
                raise
            finally:
                self.slots.release()
                if usage_values:
                    usage = usage_values[-1]
                if reserved:
                    budget.settle(estimated_input, reserved_output, usage)
                run_id = self.store.agent_run(
                    job.job_id,
                    role,
                    attempt,
                    model,
                    candidate_version,
                    timestamp,
                    (time.monotonic() - start) * 1000,
                    status,
                    usage.model_dump(),
                    result.model_dump(mode="json") if result else None,
                    error,
                    prompt_version="v2:"
                    + hashlib.sha256(messages[0]["content"].encode()).hexdigest()[:16],
                )
            if status == "completed":
                return result, run_id
        raise RuntimeError("Unreachable role state")


def compact_schema(value):
    if isinstance(value, dict):
        return {
            k: compact_schema(v)
            for k, v in value.items()
            if k not in ("title", "description", "default")
        }
    if isinstance(value, list):
        return [compact_schema(v) for v in value]
    return value


def reachable_schema(schema):
    """Discard unused definitions after a role-specific schema projection."""
    definitions = schema.get("$defs", {})
    needed = set()

    def visit(value):
        if isinstance(value, dict):
            reference = value.get("$ref", "")
            if reference.startswith("#/$defs/"):
                name = reference.rsplit("/", 1)[-1]
                if name not in needed:
                    needed.add(name)
                    visit(definitions[name])
            for key, child in value.items():
                if key != "$defs":
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(schema)
    return {**schema, "$defs": {name: definitions[name] for name in sorted(needed)}}


def _format_type(spec: dict) -> str:
    if "$ref" in spec:
        return spec["$ref"].rsplit("/", 1)[-1]
    if "const" in spec:
        return json.dumps(spec["const"], ensure_ascii=False)
    if "enum" in spec:
        return " | ".join(json.dumps(v, ensure_ascii=False) for v in spec["enum"])
    if "anyOf" in spec:
        parts = [_format_type(branch) for branch in spec["anyOf"]]
        return " | ".join(dict.fromkeys(parts))
    kind = spec.get("type")
    if kind == "null":
        return "null"
    if kind == "boolean":
        return "bool"
    if kind == "string":
        bounds = []
        if "minLength" in spec:
            bounds.append(f">={spec['minLength']}")
        if "maxLength" in spec:
            bounds.append(f"<={spec['maxLength']}")
        return f"str({','.join(bounds)})" if bounds else "str"
    if kind in ("integer", "number"):
        name = "int" if kind == "integer" else "float"
        lo, hi = spec.get("minimum"), spec.get("maximum")
        if lo is not None or hi is not None:
            return f"{name}({lo if lo is not None else ''}..{hi if hi is not None else ''})"
        return name
    if kind == "array":
        inner = _format_type(spec.get("items", {}))
        lo, hi = spec.get("minItems"), spec.get("maxItems")
        if lo is not None and hi is not None:
            return f"array<{inner}>({lo}..{hi})"
        if hi is not None:
            return f"array<{inner}>(<={hi})"
        if lo is not None:
            return f"array<{inner}>(>={lo})"
        return f"array<{inner}>"
    if kind == "object":
        required = set(spec.get("required", ()))
        fields = [
            f"{name}{'*' if name in required else '?'}:{_format_type(prop)}"
            for name, prop in spec.get("properties", {}).items()
        ]
        return "{" + ";".join(fields) + "}"
    return "any"


def terse_schema(schema: dict) -> str:
    """Render a compact typed contract preserving all enums, bounds, and required markers."""
    lines = ["Root " + _format_type(schema)]
    defs = schema.get("$defs", {})
    if defs:
        lines.append("Types:")
        for name in sorted(defs):
            lines.append(f"- {name} {_format_type(defs[name])}")
    return "\n".join(lines)
