"""Authenticated HTTP Control API exposing session, tap-interrupt, memory, and risk endpoints."""

from __future__ import annotations

import argparse
import json
import logging
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator

from companion.adapters.cli import build_core
from companion.adapters.output import RecordingOutputPort
from companion.adapters.xiaozhi.auth import AccessDenied, authenticate
from companion.cognition.base import utcnow
from companion.core.api import CompanionCore
from companion.core.config import Config
from companion.core.models import OutputEvent, TurnSignals

try:
    from companion import __version__
except ImportError:
    try:
        __version__ = importlib_metadata.version("companion-backend")
    except importlib_metadata.PackageNotFoundError:
        __version__ = "0.1.0"

logger = logging.getLogger(__name__)
MAX_BODY_BYTES = 65536


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InterruptRequest(StrictRequest):
    reason: Literal["touch_tap", "user_stop", "device_abort"] = "touch_tap"


class MemoryEditRequest(StrictRequest):
    value: str = Field(min_length=1, max_length=500)
    key: str | None = Field(default=None, min_length=1, max_length=100)
    scope: Literal["turn", "topic", "session", "until_time", "persistent"] | None = None
    mention_policy: Literal["allowed", "only_when_raised", "avoid_proactive"] | None = None


class MemoryBlockRequest(StrictRequest):
    reason: str | None = Field(default=None, max_length=300)


class PurgeRequest(StrictRequest):
    confirm: Literal["DELETE_ALL"]


class PreferencesUpdateRequest(StrictRequest):
    listen_only_default: bool | None = None
    max_questions_per_turn: Literal[0, 1] | None = None

    @field_validator("listen_only_default", mode="before")
    @classmethod
    def _validate_listen_only(cls, value: object) -> object:
        if value is not None and not isinstance(value, bool):
            raise ValueError("listen_only_default must be a boolean")
        return value

    @field_validator("max_questions_per_turn", mode="before")
    @classmethod
    def _validate_max_questions(cls, value: object) -> object:
        if value is not None and (isinstance(value, bool) or value not in (0, 1)):
            raise ValueError("max_questions_per_turn must be null, 0, or 1")
        return value


class SessionCreateRequest(StrictRequest):
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    wake: StrictBool = True

    @field_validator("session_id")
    @classmethod
    def _validate_session_id(cls, value: str | None) -> str | None:
        if value is not None:
            stripped = value.strip()
            if not stripped or "/" in value or stripped != value:
                raise ValueError(
                    "session_id must be a non-empty identifier without '/' or outer whitespace"
                )
        return value


class SessionTurnRequest(StrictRequest):
    text: str = Field(min_length=1, max_length=12000)
    input_id: str | None = Field(default=None, min_length=1, max_length=128)
    emotion: str | None = Field(default=None, max_length=64)
    events: tuple[str, ...] = ()

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text cannot be blank")
        return value

    @field_validator("input_id")
    @classmethod
    def _validate_input_id(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("input_id cannot be blank")
        return value


class SessionEndRequest(StrictRequest):
    reason: Literal["user_exit", "disconnect", "idle_timeout"] = "user_exit"


class CompanionAPIServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        core: CompanionCore,
        access_file: Path,
        *,
        cors_origin: str | None = None,
    ) -> None:
        self.core = core
        self.access_file = Path(access_file)
        self.cors_origin = cors_origin
        super().__init__(server_address, CompanionAPIHandler)


class CompanionAPIHandler(BaseHTTPRequestHandler):
    server: CompanionAPIServer

    def log_message(self, format: str, *args: object) -> None:
        logger.debug("HTTP API: " + format, *args)

    def _send_json(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.server.cors_origin:
            self.send_header("Access-Control-Allow-Origin", self.server.cors_origin)
            self.send_header(
                "Access-Control-Allow-Headers", "Authorization, Device-Id, Content-Type"
            )
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _authenticate(self) -> str | None:
        headers = {k.lower(): v for k, v in self.headers.items()}
        try:
            return authenticate({"access_file": str(self.server.access_file)}, headers)
        except (AccessDenied, ValueError, OSError):
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "AUTH_FAILED", "detail": "Invalid or missing device credentials"},
            )
            return None

    def _read_json(self, model_cls: type[BaseModel], *, allow_empty: bool = False) -> BaseModel:
        raw_length = self.headers.get("Content-Length")
        length = int(raw_length) if raw_length else 0
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("Invalid request body length")
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            if allow_empty:
                return model_cls()
            raise ValueError("Request body is required")
        data = json.loads(raw.decode("utf-8"))
        return model_cls.model_validate(data)

    def _session_summary(self, session_id: str, user_key: str) -> dict | None:
        core = self.server.core
        rt = core.sessions.get(session_id)
        if rt is not None:
            with core.user_lock(user_key), rt.lock:
                if rt.state.user_key != user_key:
                    return None
                state = rt.state.model_dump(mode="json")
        else:
            rows = core.store.query(
                "SELECT state, lifecycle FROM sessions WHERE session_id=? AND user_key=?",
                (session_id, user_key),
            )
            if not rows:
                return None
            state = json.loads(rows[0]["state"])
            state["lifecycle"] = rows[0]["lifecycle"]
        policies = core.store.query(
            "SELECT data FROM turn_policies WHERE session_id=? ORDER BY turn_id DESC LIMIT 1",
            (session_id,),
        )
        latest_policy = json.loads(policies[0]["data"]) if policies else None
        return {"session": state, "latest_policy": latest_policy}

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        if self.server.cors_origin:
            self.send_header("Access-Control-Allow-Origin", self.server.cors_origin)
            self.send_header(
                "Access-Control-Allow-Headers", "Authorization, Device-Id, Content-Type"
            )
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        if parts == ["api", "v1", "health"]:
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "mode": self.server.core.config.settings.runtime.mode,
                    "version": __version__,
                },
            )
            return
        user_key = self._authenticate()
        if user_key is None:
            return
        core = self.server.core
        if parts == ["api", "v1", "sessions", "current"]:
            active = None
            with core.registry_lock:
                candidates = [
                    rt
                    for rt in core.sessions.values()
                    if rt.state.user_key == user_key and rt.state.lifecycle == "active"
                ]
            if candidates:
                latest_rt = max(candidates, key=lambda rt: rt.state.started_at)
                active = self._session_summary(latest_rt.state.session_id, user_key)
            self._send_json(HTTPStatus.OK, active or {"session": None, "latest_policy": None})
            return
        if len(parts) == 5 and parts[:3] == ["api", "v1", "sessions"] and parts[4] == "trace":
            trace = core.export_session_trace(parts[3], user_key)
            if trace is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "SESSION_NOT_FOUND"})
                return
            self._send_json(HTTPStatus.OK, trace)
            return
        if len(parts) == 4 and parts[:3] == ["api", "v1", "sessions"]:
            summary = self._session_summary(parts[3], user_key)
            if summary is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "SESSION_NOT_FOUND"})
                return
            turns = core.store.query(
                "SELECT id, role, input_kind, text, stage, mode, card, risk_level, created_at "
                "FROM turns WHERE session_id=? ORDER BY id DESC LIMIT 30",
                (parts[3],),
            )
            self._send_json(HTTPStatus.OK, {**summary, "turns": list(reversed(turns))})
            return
        if parts == ["api", "v1", "preferences"]:
            prefs = core.get_preferences(user_key)
            self._send_json(HTTPStatus.OK, {"user_key": user_key, "preferences": prefs})
            return
        if parts == ["api", "v1", "memories"]:
            params = parse_qs(parsed.query)
            include_inactive = params.get("include_inactive", ["false"])[0].lower() in (
                "1",
                "true",
                "yes",
            )
            items = core.list_memories(user_key, include_inactive=include_inactive)
            self._send_json(
                HTTPStatus.OK,
                {
                    "user_key": user_key,
                    "items": [item.model_dump(mode="json") for item in items],
                },
            )
            return
        if parts == ["api", "v1", "risk-events"]:
            events = core.store.query(
                "SELECT r.id, r.session_id, r.turn_id, r.level, r.source, r.category, r.reason, "
                "r.detection_status, r.handled, r.handled_at, r.notification_status, r.created_at "
                "FROM risk_events r JOIN sessions s USING(session_id) "
                "WHERE s.user_key=? ORDER BY r.id DESC LIMIT 50",
                (user_key,),
            )
            self._send_json(HTTPStatus.OK, {"user_key": user_key, "events": events})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND"})

    def _require_active_session(self, session_id: str, user_key: str) -> int | None:
        core = self.server.core
        rt = core.sessions.get(session_id)
        if rt is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "SESSION_NOT_FOUND"})
            return None
        with core.user_lock(user_key), rt.lock:
            if rt.state.user_key != user_key or rt.state.lifecycle != "active":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "SESSION_NOT_FOUND"})
                return None
            return rt.state.generation

    def _handle_api_errors(self, fn, *, key_error_code: str = "NOT_FOUND") -> None:
        try:
            fn()
        except KeyError:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": key_error_code})
        except RuntimeError as error:
            status = (
                HTTPStatus.SERVICE_UNAVAILABLE
                if "persistence" in str(error).lower() or "closing" in str(error).lower()
                else HTTPStatus.CONFLICT
            )
            self._send_json(status, {"error": "CONFLICT", "detail": str(error)})
        except (ValueError, ValidationError, json.JSONDecodeError) as error:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"error": "INVALID_REQUEST", "detail": str(error)}
            )

    def _post_create_session(self, user_key: str) -> None:
        core = self.server.core
        body = self._read_json(SessionCreateRequest, allow_empty=True)
        session_id = body.session_id or uuid.uuid4().hex
        with core.registry_lock:
            if session_id in core.sessions or core.store.query(
                "SELECT 1 FROM sessions WHERE session_id=?", (session_id,)
            ):
                self._send_json(HTTPStatus.CONFLICT, {"error": "SESSION_CONFLICT"})
                return
            core.bind_output(session_id, user_key, RecordingOutputPort(core.on_playback_event))
        wake_events: list[OutputEvent] = []
        if body.wake:
            wake_turn_id = core.on_input(
                session_id, uuid.uuid4().hex, "", TurnSignals(), kind="wake"
            )
            for ev in core.respond(session_id, wake_turn_id):
                if core.dispatch(ev):
                    wake_events.append(ev)
        self._send_json(
            HTTPStatus.CREATED,
            {
                **self._session_summary(session_id, user_key),
                "outputs": [ev.model_dump(mode="json") for ev in wake_events],
            },
        )

    def _post_session_turn(self, session_id: str, user_key: str) -> None:
        core = self.server.core
        if self._require_active_session(session_id, user_key) is None:
            return
        body = self._read_json(SessionTurnRequest)
        input_id = body.input_id or uuid.uuid4().hex
        signals = TurnSignals(emotion=body.emotion, events=body.events)
        turn_id = core.on_input(session_id, input_id, body.text, signals, kind="user")
        out_events: list[OutputEvent] = []
        for ev in core.respond(session_id, turn_id):
            if core.dispatch(ev):
                out_events.append(ev)
        if not out_events:
            crisis_rows = core.store.query(
                "SELECT data FROM outputs WHERE session_id=? AND turn_id=? "
                "AND status!='cancelled' ORDER BY created_at ASC, rowid ASC",
                (session_id, turn_id),
            )
            out_events = [OutputEvent.model_validate_json(row["data"]) for row in crisis_rows]
        self._send_json(
            HTTPStatus.OK,
            {
                "turn_id": turn_id,
                "outputs": [ev.model_dump(mode="json") for ev in out_events],
                **self._session_summary(session_id, user_key),
            },
        )

    def _post_session_end(self, session_id: str, user_key: str) -> None:
        if self._session_summary(session_id, user_key) is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "SESSION_NOT_FOUND"})
            return
        body = self._read_json(SessionEndRequest, allow_empty=True)
        self.server.core.on_session_end(session_id, body.reason)
        self._send_json(HTTPStatus.OK, {"ended": True, "session_id": session_id})

    def _post_session_interrupt(self, session_id: str, user_key: str) -> None:
        generation = self._require_active_session(session_id, user_key)
        if generation is None:
            return
        body = self._read_json(InterruptRequest, allow_empty=True)
        self.server.core.on_interrupt(session_id, generation, body.reason)
        self._send_json(HTTPStatus.OK, self._session_summary(session_id, user_key))

    def _post_memory_block(self, memory_id: str, user_key: str) -> None:
        body = self._read_json(MemoryBlockRequest, allow_empty=True)
        blocked, boundary = self.server.core.block_memory(user_key, memory_id, reason=body.reason)
        self._send_json(
            HTTPStatus.OK,
            {
                "item": blocked.model_dump(mode="json"),
                "boundary": boundary.model_dump(mode="json") if boundary else None,
            },
        )

    def _post_risk_ack(self, raw_event_id: str, user_key: str) -> None:
        core = self.server.core
        try:
            event_id = int(raw_event_id)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "INVALID_EVENT_ID"})
            return
        with core.store.transaction() as db:
            row = db.execute(
                "SELECT r.id FROM risk_events r JOIN sessions s USING(session_id) "
                "WHERE r.id=? AND s.user_key=?",
                (event_id, user_key),
            ).fetchone()
            if row is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "RISK_EVENT_NOT_FOUND"})
                return
            db.execute(
                "UPDATE risk_events SET handled=1, handled_at=COALESCE(handled_at, ?) WHERE id=?",
                (utcnow().isoformat(), event_id),
            )
        updated = core.store.query(
            "SELECT id, session_id, turn_id, level, source, category, reason, "
            "detection_status, handled, handled_at, notification_status, created_at "
            "FROM risk_events WHERE id=?",
            (event_id,),
        )[0]
        self._send_json(HTTPStatus.OK, {"event": updated})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        user_key = self._authenticate()
        if user_key is None:
            return
        if parts == ["api", "v1", "sessions"]:
            self._handle_api_errors(lambda: self._post_create_session(user_key))
            return
        if len(parts) == 5 and parts[:3] == ["api", "v1", "sessions"] and parts[4] == "turns":
            self._handle_api_errors(lambda: self._post_session_turn(parts[3], user_key))
            return
        if len(parts) == 5 and parts[:3] == ["api", "v1", "sessions"] and parts[4] == "end":
            self._handle_api_errors(lambda: self._post_session_end(parts[3], user_key))
            return
        if len(parts) == 5 and parts[:3] == ["api", "v1", "sessions"] and parts[4] == "interrupt":
            self._handle_api_errors(lambda: self._post_session_interrupt(parts[3], user_key))
            return
        if parts == ["api", "v1", "memories", "purge"]:
            self._handle_api_errors(
                lambda: (
                    self._read_json(PurgeRequest),
                    self.server.core.purge_user(user_key),
                    self._send_json(HTTPStatus.OK, {"purged": True, "user_key": user_key}),
                )
            )
            return
        if len(parts) == 5 and parts[:3] == ["api", "v1", "memories"] and parts[4] == "block":
            self._handle_api_errors(
                lambda: self._post_memory_block(parts[3], user_key),
                key_error_code="MEMORY_NOT_FOUND",
            )
            return
        if len(parts) == 5 and parts[:3] == ["api", "v1", "risk-events"] and parts[4] == "ack":
            self._handle_api_errors(lambda: self._post_risk_ack(parts[3], user_key))
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND"})

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        user_key = self._authenticate()
        if user_key is None:
            return
        if parts == ["api", "v1", "preferences"]:

            def update_prefs() -> None:
                body = self._read_json(PreferencesUpdateRequest)
                if not body.model_fields_set:
                    raise ValueError("At least one preference field is required")
                if (
                    "listen_only_default" in body.model_fields_set
                    and body.listen_only_default is None
                ):
                    raise ValueError("listen_only_default cannot be null")
                kwargs: dict[str, object] = {}
                if "listen_only_default" in body.model_fields_set:
                    kwargs["listen_only_default"] = body.listen_only_default
                if "max_questions_per_turn" in body.model_fields_set:
                    kwargs["max_questions_per_turn"] = body.max_questions_per_turn
                prefs = self.server.core.set_preferences(user_key, **kwargs)
                self._send_json(HTTPStatus.OK, {"user_key": user_key, "preferences": prefs})

            self._handle_api_errors(update_prefs)
            return
        if len(parts) == 4 and parts[:3] == ["api", "v1", "memories"]:

            def edit_mem() -> None:
                body = self._read_json(MemoryEditRequest)
                updated = self.server.core.edit_memory(
                    user_key,
                    parts[3],
                    value=body.value,
                    key=body.key,
                    scope=body.scope,
                    mention_policy=body.mention_policy,
                )
                self._send_json(HTTPStatus.OK, {"item": updated.model_dump(mode="json")})

            self._handle_api_errors(edit_mem, key_error_code="MEMORY_NOT_FOUND")
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND"})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        user_key = self._authenticate()
        if user_key is None:
            return
        if len(parts) == 4 and parts[:3] == ["api", "v1", "memories"]:
            self._handle_api_errors(
                lambda: self._send_json(
                    HTTPStatus.OK,
                    {
                        "item": self.server.core.delete_memory(user_key, parts[3]).model_dump(
                            mode="json"
                        )
                    },
                ),
                key_error_code="MEMORY_NOT_FOUND",
            )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND"})


def create_api_server(
    core: CompanionCore,
    access_file: Path,
    host: str = "127.0.0.1",
    port: int = 8080,
    *,
    cors_origin: str | None = None,
) -> CompanionAPIServer:
    return CompanionAPIServer((host, port), core, access_file, cors_origin=cors_origin)


def main() -> None:
    parser = argparse.ArgumentParser(description="Kindren HTTP Control API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--config-dir", type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--access-file", type=Path, default=Path("data/device-access.json"))
    parser.add_argument("--mode", choices=["development", "demo"])
    parser.add_argument("--language", choices=["en", "zh"], default=None)
    parser.add_argument("--fake", action="store_true")
    parser.add_argument("--cors-origin", default=None)
    args = parser.parse_args()
    if args.env_file:
        load_dotenv(args.env_file, override=False)
    logging.basicConfig(level=logging.INFO)
    config = Config(args.config_dir, mode=args.mode, language=args.language)
    core = build_core(config, args.db, args.fake)
    server = create_api_server(
        core, args.access_file, args.host, args.port, cors_origin=args.cors_origin
    )
    print(f"Kindren HTTP Control API listening on http://{args.host}:{server.server_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        core.close()
        core.store.close()


if __name__ == "__main__":
    main()
