"""Session orchestration facade. Model and playback I/O never owns dialogue state."""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from collections.abc import Iterator
from contextlib import ExitStack
from datetime import datetime
from zoneinfo import ZoneInfo

from companion.cognition.models import Usage
from companion.llm.client import LLMClient
from companion.memory.models import MemoryItem
from companion.memory.service import _UNSET
from companion.store import Store

from .config import Config
from .exercise import ExercisePlayer
from .models import InputKind, OutputEvent, PlaybackEvent, RiskResult, TurnSignals
from .risk import RiskDetector
from .risk_coordinator import RiskCoordinator
from .runtime import OutputPort, SessionRuntime
from .sovereignty import SovereigntyService
from .state_machine import StateMachine
from .talker import Talker
from .trace import export_session_trace
from .turn_pipeline import TurnPipeline

__all__ = ["CompanionCore", "OutputPort", "SessionRuntime"]


class CompanionCore:
    """Public Core facade wiring runtime, risk coordination, sovereignty, trace, and turns."""

    def __init__(
        self, config: Config, store: Store, llm: LLMClient, *, recover: bool = True
    ) -> None:
        self.config, self.store, self.llm = config, store, llm
        self.sessions: dict[str, SessionRuntime] = {}
        self.registry_lock = threading.RLock()
        self.closing = False
        self.purging: set[str] = set()
        self.user_locks: dict[str, threading.RLock] = defaultdict(threading.RLock)
        self.user_epochs: dict[str, int] = {}

        from companion.cognition.interaction import Interactions
        from companion.cognition.orchestrator import Cognition
        from companion.store.lease import WriterLease

        with ExitStack() as cleanup:
            self.writer_lease = WriterLease(store.path)
            cleanup.callback(self.writer_lease.close)
            self._risk_coordinator = RiskCoordinator(self)
            cleanup.callback(self._risk_coordinator.shutdown)
            self.machine = StateMachine(config)
            self.talker = Talker(config, llm)
            self.exercise = ExercisePlayer(config)
            self.risk = RiskDetector(config, llm)
            cleanup.callback(self.risk.close)
            self.cognition = Cognition(self)
            cleanup.callback(self.cognition.close)
            self.reasoner = self.cognition.scheduler
            self.interactions = Interactions(self, self.cognition.memory)
            self._sovereignty = SovereigntyService(self)
            self._pipeline = TurnPipeline(
                self,
                risk_coordinator=self._risk_coordinator,
                memory=self.cognition.memory,
            )
            cleanup.pop_all()
        if recover:
            try:
                self.recover()
            except BaseException:
                # Recovery can already have dispatched durable tasks. Normal close
                # retains the lease if they cannot stop within the shutdown grace.
                self.close()
                raise

    def recover(self) -> None:
        """Recover durable sessions at startup while this Core owns the writer lease."""
        self._pipeline.recover()

    def user_lock(self, user_key: str) -> threading.RLock:
        return self.user_locks[user_key]

    def today(self) -> str:
        return datetime.now(ZoneInfo(self.config.settings.runtime.timezone)).date().isoformat()

    def bind_output(self, session_id: str, device_id: str, output: OutputPort) -> None:
        self._pipeline.bind_output(session_id, device_id, output)

    def on_input(
        self,
        session_id: str,
        input_id: str,
        text: str,
        signals: TurnSignals,
        kind: InputKind = "user",
    ) -> int:
        return self._pipeline.on_input(session_id, input_id, text, signals, kind)

    def record_usage(self, session_id: str, turn_id: int, name: str, usage: Usage) -> None:
        self._pipeline.record_usage(session_id, turn_id, name, usage)

    def request_risk_review(self, session_id: str, turn_id: int) -> None:
        self._risk_coordinator.request_risk_review(session_id, turn_id)

    def _risk_result(self, session_id: str, turn_id: int, risk: RiskResult, elapsed: float) -> None:
        self._risk_coordinator.risk_result(session_id, turn_id, risk, elapsed)

    def wait_notifications(self, timeout: float = 5.0) -> bool:
        return self._risk_coordinator.wait_notifications(timeout)

    def respond(self, session_id: str, turn_id: int) -> Iterator[OutputEvent]:
        return self._pipeline.respond(session_id, turn_id)

    def dispatch(self, event: OutputEvent) -> bool:
        return self._pipeline.dispatch(event)

    def on_playback_event(self, event: PlaybackEvent) -> None:
        self._pipeline.on_playback_event(event)

    def on_interrupt(self, session_id: str, generation: int, reason: str) -> None:
        self._pipeline.on_interrupt(session_id, generation, reason)

    def _invalidate_user_plans(self, user_key: str) -> None:
        self._sovereignty.invalidate_user_plans(user_key)

    def list_memories(self, user_key: str, *, include_inactive: bool = False) -> list[MemoryItem]:
        return self._sovereignty.list_memories(user_key, include_inactive=include_inactive)

    def edit_memory(
        self,
        user_key: str,
        memory_id: str,
        *,
        value: str,
        key: str | None = None,
        scope: str | None = None,
        mention_policy: str | None = None,
    ) -> MemoryItem:
        return self._sovereignty.edit_memory(
            user_key,
            memory_id,
            value=value,
            key=key,
            scope=scope,
            mention_policy=mention_policy,
        )

    def block_memory(
        self, user_key: str, memory_id: str, *, reason: str | None = None
    ) -> tuple[MemoryItem, MemoryItem | None]:
        return self._sovereignty.block_memory(user_key, memory_id, reason=reason)

    def delete_memory(self, user_key: str, memory_id: str) -> MemoryItem:
        return self._sovereignty.delete_memory(user_key, memory_id)

    def get_preferences(self, user_key: str) -> dict[str, bool | int | None]:
        return self._sovereignty.get_preferences(user_key)

    def set_preferences(
        self,
        user_key: str,
        *,
        listen_only_default: bool | None = None,
        max_questions_per_turn: int | None = _UNSET,
    ) -> dict[str, bool | int | None]:
        return self._sovereignty.set_preferences(
            user_key,
            listen_only_default=listen_only_default,
            max_questions_per_turn=max_questions_per_turn,
        )

    def export_session_trace(self, session_id: str, user_key: str) -> dict | None:
        return export_session_trace(self, session_id, user_key)

    def on_session_end(self, session_id: str, reason: str = "disconnect") -> None:
        self._pipeline.on_session_end(session_id, reason)

    def wait_idle(self, timeout: float = 25) -> bool:
        started = time.monotonic()
        return (
            self.risk.wait_idle(timeout)
            and self.reasoner.wait_idle(max(0, timeout - (time.monotonic() - started)))
            and self.wait_notifications(max(0, timeout - (time.monotonic() - started)))
        )

    def purge_user(self, user_key: str) -> None:
        self._sovereignty.purge_user(user_key)

    def close(self) -> None:
        self.closing = True
        for session_id in list(self.sessions):
            self.on_session_end(session_id, "shutdown")
        self.risk.close()
        self.cognition.close()
        self._risk_coordinator.shutdown()
        close = getattr(self.llm, "close", None)
        if close:
            close()
        self.writer_lease.close()
