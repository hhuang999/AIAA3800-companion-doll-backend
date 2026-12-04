"""Session trace export preserving existing contracts and enriching deliberation details."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from companion.store import Store

    from .api import CompanionCore


def _load_session_header(
    core: CompanionCore, session_id: str, user_key: str
) -> dict[str, Any] | None:
    rt = core.sessions.get(session_id)
    if rt is not None:
        with rt.lock:
            if rt.state.user_key != user_key:
                return None
            if rt.state.lifecycle != "closed":
                return rt.state.model_dump(mode="json")
    rows = core.store.query(
        "SELECT state, lifecycle, ended_at, end_reason, final_turn_id, summary "
        "FROM sessions WHERE session_id=? AND user_key=?",
        (session_id, user_key),
    )
    if not rows:
        return None
    row = rows[0]
    session_data = json.loads(row["state"])
    session_data["lifecycle"] = row["lifecycle"]
    for extra_field in ("ended_at", "end_reason", "final_turn_id", "summary"):
        if row[extra_field] is not None:
            session_data[extra_field] = row[extra_field]
    return session_data


def _load_turn_artifacts(store: Store, session_id: str, user_key: str) -> dict[str, dict]:
    policy_by_turn = {
        row["turn_id"]: json.loads(row["data"])
        for row in store.query(
            "SELECT turn_id, data FROM turn_policies WHERE session_id=? ORDER BY turn_id ASC",
            (session_id,),
        )
    }
    outputs_by_turn: dict[int, list[dict]] = {}
    for row in store.query(
        "SELECT turn_id, data, status, created_at, updated_at "
        "FROM outputs WHERE session_id=? ORDER BY created_at ASC, rowid ASC",
        (session_id,),
    ):
        item = json.loads(row["data"])
        item["status"] = row["status"]
        item["created_at"] = row["created_at"]
        item["updated_at"] = row["updated_at"]
        outputs_by_turn.setdefault(row["turn_id"], []).append(item)
    events_by_turn: dict[int, list[dict]] = {}
    for row in store.query(
        "SELECT turn_id, data FROM interaction_events "
        "WHERE session_id=? AND user_key=? ORDER BY recorded_at ASC, rowid ASC",
        (session_id, user_key),
    ):
        if row["turn_id"] is not None:
            events_by_turn.setdefault(row["turn_id"], []).append(json.loads(row["data"]))
    jobs_by_turn: dict[int, list[dict]] = {}
    strategy_by_turn: dict[int, dict] = {}
    for row in store.query(
        "SELECT job_id, kind, status, source_turn_id, queued_at, started_at, finished_at, data, result, error "
        "FROM cognitive_jobs WHERE session_id=? AND user_key=? ORDER BY queued_at ASC, rowid ASC",
        (session_id, user_key),
    ):
        job_data = json.loads(row["data"])
        tid = row["source_turn_id"]
        jobs_by_turn.setdefault(tid, []).append(
            {
                "job_id": row["job_id"],
                "kind": row["kind"],
                "status": row["status"],
                "source_turn_id": tid,
                "triggers": job_data.get("triggers", []),
                "queued_at": row["queued_at"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "result": json.loads(row["result"]) if row["result"] else None,
                "error": row["error"],
            }
        )
        if job_data.get("strategy_selection") is not None:
            strategy_by_turn[tid] = job_data["strategy_selection"]
    plans_by_turn: dict[int, list[dict]] = {}
    for row in store.query(
        "SELECT status, data FROM support_plans WHERE session_id=? AND user_key=? ORDER BY version ASC",
        (session_id, user_key),
    ):
        plan_data = json.loads(row["data"])
        plan_data["status"] = row["status"]
        tid = plan_data["source_turn_id"]
        plans_by_turn.setdefault(tid, []).append(plan_data)
        if tid not in strategy_by_turn and plan_data.get("strategy_selection") is not None:
            strategy_by_turn[tid] = plan_data["strategy_selection"]
    reviews_by_turn: dict[int, list[dict]] = {}
    for row in store.query(
        "SELECT a.run_id, a.job_id, a.attempt, a.model, a.prompt_version, a.candidate_version, "
        "a.started_at, a.duration_ms, a.status, a.result, a.error, j.source_turn_id "
        "FROM agent_runs a JOIN cognitive_jobs j USING(job_id) "
        "WHERE j.session_id=? AND j.user_key=? AND a.role='critic' "
        "ORDER BY a.started_at ASC, a.rowid ASC",
        (session_id, user_key),
    ):
        reviews_by_turn.setdefault(row["source_turn_id"], []).append(
            {
                "run_id": row["run_id"],
                "job_id": row["job_id"],
                "attempt": row["attempt"],
                "model": row["model"],
                "prompt_version": row["prompt_version"],
                "candidate_version": row["candidate_version"],
                "started_at": row["started_at"],
                "duration_ms": row["duration_ms"],
                "status": row["status"],
                "result": json.loads(row["result"]) if row["result"] else None,
                "error": row["error"],
            }
        )
    analyst_by_turn: dict[int, dict] = {}
    advocate_by_turn: dict[int, dict] = {}
    for row in store.query(
        "SELECT a.role, a.result, j.source_turn_id "
        "FROM agent_runs a JOIN cognitive_jobs j USING(job_id) "
        "WHERE j.session_id=? AND j.user_key=? AND a.role IN ('analysis','brief') "
        "AND a.status='completed' AND a.result IS NOT NULL "
        "ORDER BY a.started_at ASC, a.rowid ASC",
        (session_id, user_key),
    ):
        parsed = json.loads(row["result"])
        target = analyst_by_turn if row["role"] == "analysis" else advocate_by_turn
        target[row["source_turn_id"]] = parsed
    return {
        "policy": policy_by_turn,
        "outputs": outputs_by_turn,
        "events": events_by_turn,
        "jobs": jobs_by_turn,
        "strategy": strategy_by_turn,
        "plans": plans_by_turn,
        "reviews": reviews_by_turn,
        "analyst": analyst_by_turn,
        "advocate": advocate_by_turn,
    }


def _assemble_turn_trace(row: dict[str, Any], artifacts: dict[str, dict]) -> dict[str, Any]:
    tid = row["id"]
    policy = artifacts["policy"].get(tid)
    turn_plans = artifacts["plans"].get(tid, [])
    micro_brief = next(
        (p.get("micro_brief") for p in reversed(turn_plans) if p.get("micro_brief") is not None),
        policy.get("micro_brief") if policy else None,
    )
    return {
        "turn_id": tid,
        "role": row["role"],
        "input_kind": row["input_kind"],
        "text": row["text"],
        "signals": json.loads(row["signals"]),
        "stage": row["stage"],
        "mode": row["mode"],
        "card": row["card"],
        "risk_level": row["risk_level"],
        "created_at": row["created_at"],
        "emotions": policy.get("emotions", []) if policy else [],
        "subtext_cues": policy.get("subtext_cues", []) if policy else [],
        "affect_trajectory": policy.get("affect_trajectory", "initial") if policy else "initial",
        "active_boundaries": policy.get("active_boundaries", []) if policy else [],
        "policy_frame": policy,
        "deliberation": {
            "jobs": artifacts["jobs"].get(tid, []),
            "plans": turn_plans,
            "strategy_selection": artifacts["strategy"].get(tid),
            "critic_reviews": artifacts["reviews"].get(tid, []),
            "analyst_assessment": artifacts["analyst"].get(tid),
            "user_advocate": artifacts["advocate"].get(tid),
            "micro_brief": micro_brief,
        },
        "outputs": artifacts["outputs"].get(tid, []),
        "events": artifacts["events"].get(tid, []),
    }


def export_session_trace(core: CompanionCore, session_id: str, user_key: str) -> dict | None:
    """Export a session trace with policy frames, subtext/affect trajectory, and deliberation runs."""
    if not session_id or not user_key:
        return None
    with core.user_lock(user_key):
        session_data = _load_session_header(core, session_id, user_key)
        if session_data is None:
            return None
        preferences = core.cognition.memory.get_companionship_preferences(user_key)
        turn_rows = core.store.query(
            "SELECT id, role, input_kind, text, signals, stage, mode, card, risk_level, created_at "
            "FROM turns WHERE session_id=? AND user_key=? ORDER BY id ASC",
            (session_id, user_key),
        )
        artifacts = _load_turn_artifacts(core.store, session_id, user_key)
        return {
            "session": session_data,
            "preferences": preferences,
            "turns": [_assemble_turn_trace(row, artifacts) for row in turn_rows],
        }
