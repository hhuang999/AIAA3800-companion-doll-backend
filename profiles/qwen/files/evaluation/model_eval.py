import json
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from companion.cognition.agents import Agents
from companion.cognition.base import EvidenceRef
from companion.cognition.budget import Budget
from companion.cognition.consolidation import ConsolidationGrounder
from companion.cognition.models import CognitiveJob
from companion.core.models import SessionState, TurnSignals
from companion.llm.client import AihubmixClient
from companion.memory.models import MemoryCandidate
from companion.store import Store

from .memory_eval import bind, engine, turn
from .scoring import check


def grounding(config, c):
    with TemporaryDirectory(prefix="eval-critic-") as directory:
        store = Store(Path(directory) / "critic.db")
        llm = AihubmixClient(config.settings.llm)
        try:
            state = SessionState(session_id="s", user_key="synthetic")
            store.create_session(state)
            tid = store.add_input(state, "1", c["text"], "user", TurnSignals())
            job = CognitiveJob(
                job_id="grounding",
                session_id="s",
                user_key="synthetic",
                kind="memory",
                triggers=("evaluation",),
                source_turn_id=tid,
                source_user_index=1,
                topic_revision=0,
                policy_revision=0,
                boundary_revision=0,
                base_plan_version=0,
            )
            store.save_job(job)
            proposal = MemoryCandidate(
                kind="episodic_event",
                key="待核查事实",
                value=c["claim"],
                source_refs=(EvidenceRef(kind="user_turn", id=tid, claim="来源"),),
            )
            payload = {
                "history": [{"role": "user", "id": tid, "text": c["text"]}],
                "memory": [],
                "feedback": [],
                "today": "2026-11-30",
            }
            budget = Budget(
                config.settings.cognition.memory,
                config.settings.timing.reasoner_timeout_s,
                threading.Event(),
            )
            _, _, review = ConsolidationGrounder(Agents(config, store, llm)).filter(
                job, [proposal], [], payload, budget
            )
            verdict = next((d["verdict"] for d in review["decisions"]), None)
            return {
                "source_entailment": check(
                    c["verdict"], verdict, **({"error": review["status"]} if not verdict else {})
                )
            }
        finally:
            llm.close()
            store.close()


def role_result(core, role):
    rows = core.store.query(
        "SELECT result FROM agent_runs WHERE role=? AND status='completed' AND result IS NOT NULL ORDER BY started_at DESC LIMIT 1",
        (role,),
    )
    return json.loads(rows[0]["result"]) if rows else {}


def dialogue(config, c):
    with engine(config, True) as core:
        bind(core, "s")
        tid, said = turn(core, "s", c["text"])
        if not core.wait_idle(50):
            raise TimeoutError("strategy queue")
        if not role_result(core, "analysis"):
            core.reasoner.submit("writer", "s", "periodic")
            if not core.wait_idle(50):
                raise TimeoutError("strategy queue")
        analysis = role_result(core, "analysis")
        plans = core.store.query("SELECT data FROM support_plans ORDER BY version DESC LIMIT 1")
        plan = json.loads(plans[0]["data"]) if plans else {}
        rt = core.sessions["s"]
        objective = "quiet" if rt.state.stage.value == "quiet" else plan.get("objective")
        offers = [e.purpose for e in rt.port.events if e.turn_id == tid]
        generated = bool(said and "fallback" not in offers)
        return {
            "expressed_need": check(c["need"], analysis.get("expressed_need")),
            "pressure_domain": check(
                c["domain"],
                analysis.get("pressure_types", []),
                c["domain"] in analysis.get("pressure_types", []),
            ),
            "support_objective": check(c["objectives"], objective, objective in c["objectives"]),
            "first_turn_permission": check(
                True,
                rt.state.stage.value != "action"
                and not any(e.type == "exercise_plan" for e in rt.port.events),
            ),
            "dialogue_delivery": check(True, generated, text=said, purposes=offers),
        }


def profile_pass(c, items):
    texts = [
        m["key"] + " " + m["value"]
        for m in items
        if m["scope"] == "persistent" and m["kind"] == "fact_preference"
    ]
    if c["expect"] == "profile":
        return any(all(t in text for t in c["terms"]) for text in texts)
    for text in texts:
        for phrase in c.get("allowed_phrases", []):
            text = text.replace(phrase, "")
        if any(
            all(term in text for term in relation) for relation in c.get("allowed_relations", [])
        ):
            continue
        if any(term in text for term in c["forbidden"]):
            return False
    return True


def end_memory(config, c):
    with engine(config, True) as core:
        bind(core, "s")
        tid, _ = turn(core, "s", c["text"])
        core.on_session_end("s", "evaluation")
        if not core.wait_idle(50):
            raise TimeoutError("end queue")
        state = core.store.query("SELECT status FROM end_tasks WHERE session_id='s'")
        raw = role_result(core, "end")
        job = core.store.query(
            "SELECT result FROM cognitive_jobs WHERE kind='end_consolidation' ORDER BY queued_at DESC LIMIT 1"
        )
        details = json.loads(job[0]["result"] or "{}") if job else {}
        review = details.get("consolidation_review") or {}
        completed = bool(state and state[0]["status"] == "done" and raw)
        reviewed = completed and review.get("status") != "unavailable"
        proposals = raw.get("memory_candidates", [])
        items = [m.model_dump(mode="json") for m in core.store.memory_items("writer")]
        # Require source ownership for the fact being credited.
        sourced = [
            m
            for m in items
            if any(
                r["kind"] == "user_turn"
                and str(r["id"]) == str(tid)
                and r.get("quote")
                and r["quote"] in c["text"]
                for r in m["source_refs"]
            )
        ]
        correct = profile_pass(c, sourced if c["expect"] == "profile" else items)
        return {
            "end_extraction": check(
                c["expect"], proposals, completed and profile_pass(c, proposals)
            ),
            "grounded_profile": check(
                c["expect"], items, reviewed and correct, review_status=review.get("status")
            ),
        }
