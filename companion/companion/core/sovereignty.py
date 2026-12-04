"""User sovereignty controls: memory CRUD/block/purge and companionship preferences."""

from __future__ import annotations

from typing import TYPE_CHECKING

from companion.memory.models import MemoryItem
from companion.memory.service import _UNSET

from .models import Stage

if TYPE_CHECKING:
    from .api import CompanionCore


class SovereigntyService:
    """Manages user-owned memory controls, preferences, and complete data purge."""

    def __init__(self, core: CompanionCore) -> None:
        self.core = core

    def invalidate_user_plans(self, user_key: str) -> None:
        for rt in list(self.core.sessions.values()):
            if rt.state.user_key != user_key:
                continue
            with rt.lock:
                if rt.state.lifecycle == "active":
                    rt.state.policy_revision += 1
                    rt.state.active_support_plan_id = None
                    self.core.store.invalidate_plans(rt.state.session_id)
                    self.core.store.save_state(rt.state)

    def list_memories(self, user_key: str, *, include_inactive: bool = False) -> list[MemoryItem]:
        with self.core.user_lock(user_key):
            return self.core.cognition.memory.list_items(
                user_key, include_inactive=include_inactive
            )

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
        with self.core.user_lock(user_key):
            item = self.core.cognition.memory.edit_item(
                user_key,
                memory_id,
                value=value,
                key=key,
                scope=scope,
                mention_policy=mention_policy,
            )
            self.invalidate_user_plans(user_key)
        self.core.reasoner.cancel_user(user_key, reason="memory_edited")
        return item

    def block_memory(
        self, user_key: str, memory_id: str, *, reason: str | None = None
    ) -> tuple[MemoryItem, MemoryItem | None]:
        with self.core.user_lock(user_key):
            blocked, boundary = self.core.cognition.memory.block_item(
                user_key, memory_id, reason=reason
            )
            self.invalidate_user_plans(user_key)
        self.core.reasoner.cancel_user(user_key, reason="memory_blocked")
        return blocked, boundary

    def delete_memory(self, user_key: str, memory_id: str) -> MemoryItem:
        with self.core.user_lock(user_key):
            deleted = self.core.cognition.memory.delete_item(user_key, memory_id)
            self.invalidate_user_plans(user_key)
        self.core.reasoner.cancel_user(user_key, reason="memory_deleted")
        return deleted

    def get_preferences(self, user_key: str) -> dict[str, bool | int | None]:
        with self.core.user_lock(user_key):
            return self.core.cognition.memory.get_companionship_preferences(user_key)

    def set_preferences(
        self,
        user_key: str,
        *,
        listen_only_default: bool | None = None,
        max_questions_per_turn: int | None = _UNSET,
    ) -> dict[str, bool | int | None]:
        changed = False
        withdrawals: list[tuple[str, object | None, int]] = []
        with self.core.user_lock(user_key):
            if user_key in self.core.purging:
                raise RuntimeError("User is being purged")
            before = self.core.cognition.memory.get_companionship_preferences(user_key)
            updated = self.core.cognition.memory.set_companionship_preferences(
                user_key,
                listen_only_default=listen_only_default,
                max_questions_per_turn=max_questions_per_turn,
            )
            changed = updated != before
            if changed:
                self.invalidate_user_plans(user_key)
                for rt in list(self.core.sessions.values()):
                    if rt.state.user_key != user_key:
                        continue
                    with rt.lock:
                        if (
                            rt.state.lifecycle == "active"
                            and updated["listen_only_default"]
                            and rt.state.pending_offer is not None
                        ):
                            rt.state.pending_offer = None
                            if rt.state.stage in (Stage.permission, Stage.action):
                                self.core.machine.move(rt.state, Stage.explore)
                            rt.state.generation += 1
                            for cancel in rt.cancels.values():
                                cancel.set()
                            self.core.store.save_state(rt.state)
                            self.core.store.cancel_outputs(rt.state.session_id, rt.state.generation)
                            withdrawals.append((rt.state.session_id, rt.port, rt.state.generation))
        if changed:
            for sid, port, generation in withdrawals:
                if port:
                    port.cancel_before(sid, generation)
            self.core.reasoner.cancel_user(user_key, reason="preferences_updated")
        return updated

    def purge_user(self, user_key: str) -> None:
        with self.core.registry_lock:
            self.core.purging.add(user_key)
            self.core.user_epochs[user_key] = self.core.user_epochs.get(user_key, 0) + 1
            sessions = [
                key for key, rt in self.core.sessions.items() if rt.state.user_key == user_key
            ]
        self.core.reasoner.cancel_user(user_key, reason="purge")
        for session_id in sessions:
            self.core.on_session_end(session_id, "purge")
        if not self.core.risk.wait_idle(
            self.core.config.settings.timing.shutdown_grace_s
        ) or not self.core.reasoner.wait_idle(
            self.core.config.settings.timing.shutdown_grace_s, user_key
        ):
            raise TimeoutError("Cannot purge while callbacks are still running")
        self.core.store.purge_user(user_key)
        with self.core.registry_lock:
            for session_id in sessions:
                self.core.sessions.pop(session_id, None)
            self.core.purging.discard(user_key)
