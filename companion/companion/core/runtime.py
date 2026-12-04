"""Runtime session state container and output port protocol."""

from __future__ import annotations

import threading
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Protocol

from .models import OutputEvent, RiskResult, SessionState, Snapshot, TurnContext


class OutputPort(Protocol):
    """Transport boundary for submitting outputs and cancelling stale generations."""

    def submit(self, event: OutputEvent) -> None: ...

    def cancel_before(self, session_id: str, generation: int) -> None: ...


@dataclass
class SessionRuntime:
    """In-memory execution state and locks for one active or ending session."""

    state: SessionState
    snapshot: Snapshot
    port: OutputPort | None
    lock: threading.RLock = field(default_factory=threading.RLock)
    contexts: dict[int, TurnContext] = field(default_factory=dict)
    cancels: dict[int, threading.Event] = field(default_factory=dict)
    risks: dict[int, RiskResult] = field(default_factory=dict)
    risk_futures: dict[int, Future] = field(default_factory=dict)
    metrics: dict[int, dict] = field(default_factory=dict)
    outputs: dict[str, OutputEvent] = field(default_factory=dict)
    crisis_sent: set[int] = field(default_factory=set)
    action_counted: set[int] = field(default_factory=set)
    responded: set[int] = field(default_factory=set)
    risk_deliveries: set[tuple[int, str, str, str]] = field(default_factory=set)
    closing_counted: set[int] = field(default_factory=set)
    persistence_failed: bool = False
    risk_reviews: set[int] = field(default_factory=set)
