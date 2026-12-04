"""Sourced memory commits and bounded Chinese-aware retrieval."""

import json
import uuid
from zoneinfo import ZoneInfo

from companion.cognition.base import EvidenceRef, utcnow
from companion.core.nlu import parse_explicit_boundary

from .concepts import enriched_terms, targets_overlap
from .models import MemoryBundle, MemoryCandidate, MemoryItem

COMPANIONSHIP_PREFERENCES_FIELD = "companionship_preferences"
_UNSET = object()


def estimate_tokens(value: object) -> int:
    # Conservative reservation heuristic: 2 tokens/non-ASCII character and
    # 1 token/2 ASCII characters plus message overhead. Provider usage is authoritative.
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    ascii_count = sum(ord(char) < 128 for char in text)
    return (ascii_count + 1) // 2 + 2 * (len(text) - ascii_count) + 32


def applicable(item, state, now):
    if (
        item.status != "active"
        or item.valid_from > now
        or (item.expires_at and item.expires_at <= now)
    ):
        return False
    return {
        "persistent": True,
        "until_time": True,
        "session": item.scope_ref == state.session_id,
        "topic": item.scope_ref == f"{state.session_id}:{state.topic_revision}",
        "turn": item.scope_ref == f"{state.session_id}:{state.latest_turn_id}",
    }[item.scope]


class MemoryService:
    def __init__(self, store, timezone_name="Asia/Shanghai", clock=utcnow):
        self.store, self.timezone, self.clock = store, ZoneInfo(timezone_name), clock

    def scope_candidate(self, candidate, state):
        refs = {
            "session": state.session_id,
            "topic": f"{state.session_id}:{state.topic_revision}",
            "turn": f"{state.session_id}:{state.latest_turn_id}",
        }
        if candidate.scope in refs:
            if candidate.scope_ref and candidate.scope_ref != refs[candidate.scope]:
                raise ValueError("Memory scope does not match source context")
            return candidate.model_copy(update={"scope_ref": refs[candidate.scope]})
        return candidate

    def _insert_memory_item(self, db, item: MemoryItem) -> None:
        db.execute(
            "INSERT INTO memory_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                item.memory_id,
                item.user_key,
                item.kind,
                item.key,
                item.scope,
                item.scope_ref,
                item.expires_at.isoformat() if item.expires_at else None,
                item.status,
                item.version,
                item.supersedes_id,
                item.source_cursor,
                item.model_dump_json(),
                None,
            ),
        )
        for ref in item.source_refs:
            db.execute(
                "INSERT OR IGNORE INTO memory_sources VALUES (?,?,?)",
                (item.memory_id, ref.kind, str(ref.id)),
            )

    def _retire_active_item(
        self,
        db,
        user_key: str,
        memory_id: str,
        new_status: str,
        *,
        action_verb: str,
        record_correction: bool = True,
    ) -> MemoryItem:
        row = db.execute(
            "SELECT data FROM memory_items WHERE memory_id=? AND user_key=?",
            (memory_id, user_key),
        ).fetchone()
        if row is None:
            raise KeyError("Memory not found")
        old = MemoryItem.model_validate_json(row[0])
        if old.status != "active":
            raise ValueError(f"Only active memories can be {action_verb}")
        self.store.set_memory_status(db, old, new_status)
        if record_correction:
            latest_turn = db.execute(
                "SELECT id FROM turns WHERE user_key=? AND role='user' ORDER BY id DESC LIMIT 1",
                (user_key,),
            ).fetchone()
            if latest_turn is not None:
                db.execute(
                    "INSERT INTO memory_corrections VALUES (?,?,?,?) ON CONFLICT(user_key,kind,key) DO UPDATE SET source_turn_id=MAX(memory_corrections.source_turn_id,excluded.source_turn_id)",
                    (user_key, old.kind, old.key, latest_turn[0]),
                )
        return old

    def commit(self, candidates, state, source_cursor, allowed=None, db=None):
        if db is None:
            with self.store.transaction() as connection:
                return self.commit(candidates, state, source_cursor, allowed, connection)
        results = []
        changed = boundary_changed = False
        for candidate in candidates:
            try:
                feedback_ids = set()
                candidate = self.scope_candidate(candidate, state)
                self.store.validate_refs(state.user_key, candidate.source_refs, allowed, db)
                if candidate.support or candidate.feedback_valence != "unknown":
                    events = [
                        json.loads(
                            db.execute(
                                "SELECT data FROM interaction_events WHERE event_id=? AND user_key=?",
                                (str(ref.id), state.user_key),
                            ).fetchone()[0]
                        )
                        for ref in candidate.source_refs
                        if ref.kind == "interaction_event"
                    ]
                    if candidate.kind != "support_experience" or not any(
                        event["event_type"] == "explicit_feedback"
                        and event["payload"]["attribution"] == "explicit"
                        and event["payload"]["valence"] == candidate.feedback_valence
                        and event["payload"].get("support")
                        == (candidate.support.model_dump() if candidate.support else None)
                        for event in events
                    ):
                        raise ValueError("Support attribution requires matching explicit feedback")
                    feedback_ids = {
                        event["event_id"]
                        for event in events
                        if event["event_type"] == "explicit_feedback"
                        and event["payload"]["attribution"] == "explicit"
                        and event["payload"]["valence"] == candidate.feedback_valence
                        and event["payload"].get("support")
                        == (candidate.support.model_dump() if candidate.support else None)
                    }
                for ref in candidate.source_refs:
                    if (
                        ref.kind == "memory"
                        and not db.execute(
                            "SELECT 1 FROM memory_items WHERE memory_id=? AND user_key=? AND status='active'",
                            (str(ref.id), state.user_key),
                        ).fetchone()
                    ):
                        raise ValueError("Referenced memory has been corrected")
                if candidate.epistemic_status in ("hypothesized", "legacy_unverified"):
                    raise ValueError("Unconfirmed candidate cannot become a long-term fact")
                if candidate.expires_at and candidate.expires_at <= self.clock():
                    raise ValueError("Memory scope expired")
                # Observed execution is distinct from explicit subjective benefit.
                if candidate.kind in ("interaction_boundary", "fact_preference") and not any(
                    ref.kind == "user_turn" for ref in candidate.source_refs
                ):
                    raise ValueError("Boundary/preference requires explicit user evidence")
                if (
                    candidate.kind == "support_experience"
                    and candidate.epistemic_status == "stated"
                    and not any(ref.kind == "user_turn" for ref in candidate.source_refs)
                ):
                    raise ValueError("Support benefit requires user evidence")
                corrected = db.execute(
                    "SELECT source_turn_id FROM memory_corrections WHERE user_key=? AND kind=? AND key=?",
                    (state.user_key, candidate.kind, candidate.key),
                ).fetchone()
                if corrected and corrected[0] > source_cursor:
                    raise ValueError("Explicit correction invalidated this old source")
                active = [
                    MemoryItem.model_validate_json(row[0])
                    for row in db.execute(
                        "SELECT data FROM memory_items WHERE user_key=? AND status IN ('active','invalidated')",
                        (state.user_key,),
                    )
                ]
                previous = next((m for m in active if m.memory_id == candidate.supersedes_id), None)
                if candidate.supersedes_id and (
                    previous is None or candidate.expected_version != previous.version
                ):
                    raise ValueError("Memory dependency conflict")
                # Core and consolidation may describe the same explicit feedback
                # using different keys. Its event identity, not wording, owns it.
                if candidate.kind == "support_experience" and feedback_ids:
                    duplicate = next(
                        (
                            item
                            for item in active
                            if item.status == "active"
                            and item.kind == "support_experience"
                            and item.support == candidate.support
                            and item.feedback_valence == candidate.feedback_valence
                            and feedback_ids.intersection(
                                str(ref.id)
                                for ref in item.source_refs
                                if ref.kind == "interaction_event"
                            )
                        ),
                        None,
                    )
                    if duplicate:
                        results.append("duplicate:" + duplicate.memory_id)
                        continue
                same = [
                    m
                    for m in active
                    if m.kind == candidate.kind
                    and m.key == candidate.key
                    and m.scope == candidate.scope
                    and m.scope_ref == candidate.scope_ref
                ]
                if same:
                    newest = max(same, key=lambda m: m.source_cursor)
                    if newest.source_cursor > source_cursor:
                        raise ValueError("A later correction owns this key")
                    if (
                        newest.value == candidate.value
                        and newest.boundary_rule == candidate.boundary_rule
                    ):
                        results.append("duplicate:" + newest.memory_id)
                        continue
                    previous = previous or newest
                # A key corrected in any session also blocks late results in an old scope.
                newer = db.execute(
                    "SELECT 1 FROM memory_items WHERE user_key=? AND kind=? AND key=? AND source_cursor>?",
                    (state.user_key, candidate.kind, candidate.key, source_cursor),
                ).fetchone()
                if newer:
                    raise ValueError("Later source supersedes this candidate")
                item = MemoryItem(
                    **candidate.model_dump(exclude={"supersedes_id"}),
                    memory_id=uuid.uuid4().hex,
                    user_key=state.user_key,
                    source_cursor=source_cursor,
                    supersedes_id=previous.memory_id if previous else None,
                    version=previous.version + 1 if previous else 1,
                )
                if previous:
                    self.store.set_memory_status(db, previous, "superseded")
                self._insert_memory_item(db, item)
                changed = True
                boundary_changed |= item.kind == "interaction_boundary"
                results.append("accepted:" + item.memory_id)
            except ValueError as error:
                results.append("rejected:" + str(error))
        if changed:
            db.execute(
                "UPDATE user_revisions SET memory_revision=memory_revision+1,boundary_revision=boundary_revision+? WHERE user_key=?",
                (int(boundary_changed), state.user_key),
            )
        return tuple(results)

    def retrieve(self, state, query, budget=1200, *, proactive=False):
        now = self.clock()
        revisions = self.store.revisions(state.user_key)
        items = [m for m in self.store.memory_items(state.user_key) if applicable(m, state, now)]
        boundaries = tuple(
            m for m in items if m.kind == "interaction_boundary" and m.epistemic_status == "stated"
        )
        candidates = []
        query_terms = enriched_terms(query)
        for item in items:
            if item.kind == "interaction_boundary" or item.epistemic_status == "legacy_unverified":
                continue
            relevance = len(enriched_terms(item.value + item.key) & query_terms)
            raised = relevance > 0
            blocked = any(
                b.target
                and b.boundary_rule in ("no_topic_probe", "no_memory_mention")
                and targets_overlap(b.target, item.value + item.key)
                for b in boundaries
            )
            if (item.mention_policy != "allowed" or blocked) and (proactive or not raised):
                continue
            if item.sensitivity == "sensitive" and not raised:
                continue
            age_days = max(0, (now - item.recorded_at).total_seconds() / 86400)
            recent = self.store.query(
                "SELECT data FROM turn_policies WHERE session_id=? ORDER BY turn_id DESC LIMIT 3",
                (state.session_id,),
            )
            repeated = sum(item.memory_id in r["data"] for r in recent)
            score = (
                relevance * 8
                + item.importance
                + (3 if item.kind == "support_experience" else 0)
                - min(age_days, 30) / 10
                - repeated * 4
            )
            candidates.append((score, item))
        selected = []
        for _, item in sorted(candidates, key=lambda x: (-x[0], -x[1].source_cursor)):
            projection = [self.project(m) for m in selected + [item]]
            if estimate_tokens(projection) <= budget:
                selected.append(item)
        return MemoryBundle(
            boundaries=boundaries,
            items=tuple(selected),
            **revisions,
            estimated_tokens=estimate_tokens([self.project(m) for m in selected]),
        )

    @staticmethod
    def project(item):
        return {
            "id": item.memory_id,
            "kind": item.kind,
            "key": item.key,
            "value": item.value,
            "scope": item.scope,
            "source": [(r.kind, r.id) for r in item.source_refs],
            "mention": item.mention_policy,
            "support": item.support.model_dump() if item.support else None,
            "feedback_valence": item.feedback_valence,
            "recorded_at": item.recorded_at.isoformat(),
            "event_time": item.event_time.isoformat() if item.event_time else None,
        }

    def list_items(self, user_key: str, *, include_inactive: bool = False) -> list[MemoryItem]:
        query = (
            "SELECT data FROM memory_items WHERE user_key=? ORDER BY source_cursor DESC, rowid DESC"
            if include_inactive
            else "SELECT data FROM memory_items WHERE user_key=? AND status='active' ORDER BY source_cursor DESC, rowid DESC"
        )
        rows = self.store.query(query, (user_key,))
        return [MemoryItem.model_validate_json(row["data"]) for row in rows]

    def edit_item(
        self,
        user_key: str,
        memory_id: str,
        *,
        value: str,
        key: str | None = None,
        scope: str | None = None,
        mention_policy: str | None = None,
    ) -> MemoryItem:
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 500:
            raise ValueError("Memory value must be 1..500 characters")
        with self.store.transaction() as db:
            old = self._retire_active_item(
                db, user_key, memory_id, "superseded", action_verb="edited", record_correction=False
            )
            new_scope = scope or old.scope
            new_scope_ref = None if new_scope in ("persistent", "until_time") else old.scope_ref
            candidate_data = {
                **old.model_dump(include=set(MemoryCandidate.model_fields)),
                "key": (key or old.key).strip(),
                "value": cleaned,
                "scope": new_scope,
                "scope_ref": new_scope_ref,
                "mention_policy": mention_policy or old.mention_policy,
                "supersedes_id": old.memory_id,
                "expected_version": old.version,
            }
            validated = MemoryCandidate.model_validate(candidate_data)
            updated = MemoryItem(
                **validated.model_dump(),
                memory_id=uuid.uuid4().hex,
                user_key=user_key,
                recorded_at=self.clock(),
                status="active",
                version=old.version + 1,
                source_cursor=old.source_cursor,
            )
            self._insert_memory_item(db, updated)
            db.execute(
                "UPDATE user_revisions SET memory_revision=memory_revision+1,boundary_revision=boundary_revision+? WHERE user_key=?",
                (int(updated.kind == "interaction_boundary"), user_key),
            )
            return updated

    def block_item(
        self, user_key: str, memory_id: str, *, reason: str | None = None
    ) -> tuple[MemoryItem, MemoryItem | None]:
        with self.store.transaction() as db:
            old = self._retire_active_item(
                db, user_key, memory_id, "blocked", action_verb="blocked"
            )
            blocked = old.model_copy(update={"status": "blocked"})
            latest_turn = db.execute(
                "SELECT id FROM turns WHERE user_key=? AND role='user' ORDER BY id DESC LIMIT 1",
                (user_key,),
            ).fetchone()
            created_boundary: MemoryItem | None = None
            if old.kind != "interaction_boundary":
                target = (old.value if old.key == "nickname" else old.key)[:100]
                bkey = f"no_memory_mention:{target}"[:100]
                existing_b = [
                    MemoryItem.model_validate_json(r[0])
                    for r in db.execute(
                        "SELECT data FROM memory_items WHERE user_key=? AND kind='interaction_boundary' AND key=? AND status='active'",
                        (user_key, bkey),
                    )
                ]
                prev_b = existing_b[-1] if existing_b else None
                for b in existing_b:
                    self.store.set_memory_status(db, b, "superseded")
                refs = tuple(
                    r
                    for r in old.source_refs
                    if r.kind != "memory"
                    or db.execute(
                        "SELECT 1 FROM memory_items WHERE memory_id=? AND user_key=? AND status='active'",
                        (str(r.id), user_key),
                    ).fetchone()
                )
                if not refs and latest_turn is not None:
                    refs = (
                        EvidenceRef(kind="user_turn", id=latest_turn[0], claim="用户主动屏蔽记忆"),
                    )
                if refs:
                    created_boundary = MemoryItem(
                        kind="interaction_boundary",
                        key=bkey,
                        value=(reason or f"屏蔽记忆：{old.value}")[:500],
                        epistemic_status="stated",
                        source_refs=refs,
                        scope="persistent",
                        valid_from=self.clock(),
                        mention_policy="avoid_proactive",
                        boundary_rule="no_memory_mention",
                        target=target,
                        memory_id=uuid.uuid4().hex,
                        user_key=user_key,
                        recorded_at=self.clock(),
                        status="active",
                        version=(prev_b.version + 1) if prev_b else 1,
                        supersedes_id=prev_b.memory_id if prev_b else None,
                        source_cursor=latest_turn[0] if latest_turn else old.source_cursor,
                    )
                    self._insert_memory_item(db, created_boundary)
            db.execute(
                "UPDATE user_revisions SET memory_revision=memory_revision+1,boundary_revision=boundary_revision+1 WHERE user_key=?",
                (user_key,),
            )
            return blocked, created_boundary

    def delete_item(self, user_key: str, memory_id: str) -> MemoryItem:
        with self.store.transaction() as db:
            old = self._retire_active_item(
                db, user_key, memory_id, "invalidated", action_verb="deleted"
            )
            db.execute(
                "UPDATE user_revisions SET memory_revision=memory_revision+1,boundary_revision=boundary_revision+? WHERE user_key=?",
                (int(old.kind == "interaction_boundary"), user_key),
            )
            return old.model_copy(update={"status": "invalidated"})

    @staticmethod
    def _parse_companionship_preferences(raw: str | None) -> dict[str, bool | int | None]:
        default: dict[str, bool | int | None] = {
            "listen_only_default": False,
            "max_questions_per_turn": None,
        }
        if not raw:
            return default
        data = json.loads(raw)
        if not isinstance(data, dict):
            return default
        listen_only = data.get("listen_only_default", False)
        max_q = data.get("max_questions_per_turn", None)
        return {
            "listen_only_default": bool(listen_only),
            "max_questions_per_turn": max_q
            if (max_q is None or (not isinstance(max_q, bool) and max_q in (0, 1)))
            else None,
        }

    def get_companionship_preferences(self, user_key: str) -> dict[str, bool | int | None]:
        if not user_key:
            raise ValueError("user_key is required")
        rows = self.store.query(
            "SELECT value FROM profile WHERE user_key=? AND field=?",
            (user_key, COMPANIONSHIP_PREFERENCES_FIELD),
        )
        return self._parse_companionship_preferences(rows[0]["value"] if rows else None)

    def set_companionship_preferences(
        self,
        user_key: str,
        *,
        listen_only_default: bool | None = None,
        max_questions_per_turn: int | None = _UNSET,
        source_turn_id: int = 0,
    ) -> dict[str, bool | int | None]:
        if not user_key:
            raise ValueError("user_key is required")
        if listen_only_default is not None and not isinstance(listen_only_default, bool):
            raise ValueError("listen_only_default must be a boolean")
        if max_questions_per_turn is not _UNSET and (
            max_questions_per_turn is not None
            and (isinstance(max_questions_per_turn, bool) or max_questions_per_turn not in (0, 1))
        ):
            raise ValueError("max_questions_per_turn must be None, 0, or 1")
        now = self.clock().isoformat()
        with self.store.transaction() as db:
            db.execute(
                "INSERT OR IGNORE INTO users(user_key,created_at) VALUES (?,?)",
                (user_key, now),
            )
            db.execute(
                "INSERT OR IGNORE INTO user_revisions(user_key) VALUES (?)",
                (user_key,),
            )
            row = db.execute(
                "SELECT value FROM profile WHERE user_key=? AND field=?",
                (user_key, COMPANIONSHIP_PREFERENCES_FIELD),
            ).fetchone()
            current = self._parse_companionship_preferences(row[0] if row else None)
            updated: dict[str, bool | int | None] = {
                "listen_only_default": (
                    listen_only_default
                    if listen_only_default is not None
                    else current["listen_only_default"]
                ),
                "max_questions_per_turn": (
                    max_questions_per_turn
                    if max_questions_per_turn is not _UNSET
                    else current["max_questions_per_turn"]
                ),
            }
            turn_id = int(source_turn_id)
            db.execute(
                "INSERT INTO profile VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(user_key,field) DO UPDATE SET "
                "value=excluded.value,source_turn_id=excluded.source_turn_id,"
                "source_turn_ids=excluded.source_turn_ids,updated_at=excluded.updated_at",
                (
                    user_key,
                    COMPANIONSHIP_PREFERENCES_FIELD,
                    json.dumps(updated, ensure_ascii=False, separators=(",", ":")),
                    turn_id,
                    json.dumps([turn_id] if turn_id else []),
                    now,
                ),
            )
            return updated

    def explicit_boundary(self, text, state, turn_id):
        """Conservative bilingual controls; scoped topic extraction avoids global false blocks."""
        return parse_explicit_boundary(text, turn_id, now=self.clock(), tz=self.timezone)
