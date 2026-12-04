# Kindren Backend: Setup, Runtime & Engineering Guide

This guide covers local installation, CLI and dashboard operation, authenticated HTTP API and Xiaozhi ESP32-S3 hardware integration, reproducible evaluation, and source navigation for **Kindren**.

- **Project Overview**: [README.md](README.md) · [Product Specification](PRODUCT.md)
- **Public Interactive Showcase**: <https://hhuang999.github.io/AIAA3800-companion-doll-backend/>
- **Research & Architecture Monograph**: <https://hhuang999.github.io/AIAA3800-companion-doll-backend/research-design/>
- **Backend API & Hardware Contract**: [`companion/docs/BACKEND_API_CONTRACT.md`](companion/docs/BACKEND_API_CONTRACT.md)
- **Closed-Loop HCI Evaluation**: [`companion/docs/evidence/HCI_CLOSED_LOOP_EVAL.md`](companion/docs/evidence/HCI_CLOSED_LOOP_EVAL.md)
- **Bilingual Technical Spec, BibTeX & Figures**: [`companion/docs/reference-pack/README.md`](companion/docs/reference-pack/README.md)
- **Operations & Handoff**: [`AGENTS.md`](AGENTS.md) · [Engineering Review](companion/docs/ENGINEERING_REVIEW.md) · [Live Naturalness & Ablation](companion/docs/evidence/LIVE_NATURALNESS_AND_ABLATION.md) · [V2 Operations](companion/docs/V2_OPERATIONS.md) · [Xiaozhi Handoff](companion/docs/XIAOZHI_HANDOFF.md)
- **Branches & Reproducibility**: `main` hosts the modularized architecture, subtext/trajectory awareness, `User-Advocate` + `SurgicalPatch` deliberation, `282` offline pytest checks, `7/7` deterministic closed-loop suites, and `9/9` live bilingual + single-prompt ablation runs; branch `v2` preserves the exact `243`-test initial report baseline snapshot.

---

## 1. Architecture & Content Configuration

Kindren is a modular Python 3.10 monolith (`companion/companion/`) structured around **One Core, Three Lanes**:

- **`CompanionCore` (`core/api.py`) & Modular Core Services**: Thin facade wiring `TurnPipeline` (`core/turn_pipeline.py`), `RiskCoordinator` (`core/risk_coordinator.py`), `SovereigntyService` (`core/sovereignty.py`), `export_session_trace` (`core/trace.py`), `StateMachine` (`core/state_machine.py`), and unified bilingual `core/nlu.py` (`detect_language`, single-step natural spoken consent in `matches_transition`, `detect_preference_updates`, `parse_explicit_boundary`) for session lifecycle, single-step `PendingOffer` consent (without `clarify_offer`), Tap-to-Stop `generation` cancellation, and persistent `companionship_preferences` (`listen_only_default`, `max_questions_per_turn`).
- **Lane 1 — Real-Time Voice (`core/talker.py`, `core/output_rail.py`, `adapters/xiaozhi.py`)**: Reads the committed `TurnPolicyFrame` (including `subtext_cues`, `affect_trajectory`, and `micro_brief`), renders native `zh`/`en` prompts, enforces slimmed `OutputRail` guardrails (preserving 4 severe abort redlines `rail_medical`, `rail_appearance`, `rail_intimate`, `rail_guarantee` while removing false-positive empathy blocks) and per-turn `question_budget` (cross-turn `?` lock removed; 1 natural question allowed unless constrained by `quiet`, `low_energy_companionship`, `max_questions_per_turn=0`, stop cues, `no_topic_probe`, or `exhaustion` rest), streams contextualized offers (`action_offer`, `exercise_offer`, `offer_expired`), and dispatches `>= 8`-char clauses into `60 ms` in-memory Opus frames (`PyAV` + `opuslib_next` with 64-entry LRU cache).
- **Lane 2 — Bounded 4-Role Multi-Agent Deliberation (`cognition/`)**: Runs `Blind User-Advocate` (`brief.j2` -> `ReviewBrief` with `unspoken_need` & `anti_annoyance_cues`) // `Affect & Subtext Analyst` (`analysis.j2` -> `SituationAssessment` with `subtext`, `subtext_cues`, `emotion_trajectory`) -> `Catalog` -> `Adaptive Strategy Planner` (`planner.j2` -> `PlanCandidate` with `ConversationalMicroBrief` & Tier-1 stances `attuned_listen`/`tentative_reflect`/`low_energy_companionship`/`quiet_presence`) -> `Pragmatic & Boundary Critic` (`critic.j2` -> `ReviewResult` with `SurgicalPatch` for zero-replan localized tweaks) plus `Plan-Delta Compatibility Checker` (`delta.j2`), within `8 LLM Calls / 20 s` and native `zh`/`en` prompt selection (`detect_language` in `agents.py`). `Catalog` filters **9 strategy cards** and **3 `< 90s` fixed-audio exercises** (`breathing_60s` 43.5s, `grounding` 41.7s, `bedtime` 39.0s; 24 pre-synthesized segments) under 4 contextual exclusions (`exhaustion` freezes uninvited tasks, `bedtime` blocks daytime cards, `unsafe_relationship` limits choices to voluntary `safe_support`, and `body_focus_distress` excludes `breathing_60s`/`bedtime` while substituting eyes-open `grounding`), while factoring in explicit cross-session `support_experience` feedback. Updates pass native validation in `cognition/publisher.py` (sharing `content/catalog.py` eligibility helpers) and publish via quadruple-version transactional CAS (`topic_revision`, `policy_revision`, `boundary_revision`, `base_plan_version`).
- **Lane 3 — Grounded Memory & Quiet Safety (`memory/`, `core/emotion.py`, `core/risk.py`)**: Parses 5D `EmotionRecord` context plus `SubtextCue` (`ironic_minimization`, `rest_guilt`, `burden_withdrawal`, `mixed_affect`) and `AffectTrajectory` (`initial`, `escalating`, `stuck`, `relieving`), extracts typed memory items under a `2 Calls / 20 s` budget (`ConsolidationGrounder` premise-entailment check + 8 bilingual concept clusters: `parent_family`, `exam_grade`, `peer_school`, `future_track`, `sleep_burnout`, `appearance_self`, `time_plan`, `identity_name`), while an orthogonal L1/L2 risk check (`RiskCoordinator`) halts audio on crisis and switches the session to fixed support (`crisis.yaml`) with optional bounded webhook notification.

[![One Core, Three Lanes System Architecture](docs/assets/diagrams/06-system-architecture.png)](https://hhuang999.github.io/AIAA3800-companion-doll-backend/)

---

## 2. Quickstart & Local Commands

After completing environment setup (Section 3) and configuring `.env` (`AIHUBMIXKEY` for live-model runs), run commands from the repository root in PowerShell:

```powershell
# Offline CLI session (FakeLLM, zero external API calls)
./scripts/run.ps1 fake --db data/development.db

# Live-model CLI session (uses AIHUBMIXKEY from .env)
./scripts/run.ps1 live --db data/development.db

# Authenticated HTTP Control API (for frontend & hardware clients; default 127.0.0.1:8080)
./scripts/run.ps1 api --db data/development.db --access-file data/device-access.json --port 8080

# Read-only WAL Streamlit telemetry dashboard (http://127.0.0.1:8501)
./scripts/run.ps1 dashboard --db data/development.db
```

Supported CLI commands include `/policy`, `/memory`, `/jobs`, `/state`, `/preferences`, `/tap`, `/wait`, `/cry <text>`, `/emotion <LABEL> <text>`, `/end`, and `/quit`. Scenario replay and real-time exercise pacing can also be tested offline:

```powershell
./scripts/run.ps1 fake --realtime
./scripts/run.ps1 fake --scenario companion/tests/scenarios/08_permission.yaml
```

---

## 3. Environment Installation

Requires Python 3.10+. No host-specific local paths are required:

**macOS / Linux (`bash`):**

```sh
./scripts/setup.sh
# Or point to a specific Python 3.10+ interpreter:
# ./scripts/setup.sh <path-to-python>
```

**Windows (`PowerShell` + `uv`):**

```powershell
./scripts/setup.ps1
# Or specify an explicit Python 3.10 interpreter:
# ./scripts/setup.ps1 -Python <path-to-python>
```

**Manual cross-platform `pip` / `uv` equivalent:**

```sh
python -m venv .venv
pip install -e "./companion[test]"
```

The Windows virtual environment Python lives at `.venv/Scripts/python.exe` (and POSIX at `.venv/bin/python`). Copy `.env.example` to `.env`; process environment variables override `.env`. Plaintext keys are never persisted in source, config, or SQLite.

---

## 4. Verification, Evaluation & Benchmarks

```powershell
# Offline quality gate: Ruff lint, formatting check, and offline pytest (no network calls)
./scripts/run.ps1 test   # or ./scripts/run.sh test (or: python scripts/check.py)

# Deterministic closed-loop HCI evaluation (7 suites: 5D emotion, preferences, feedback adaptation, Tap-to-Stop, API/memory sovereignty, Lin walkthrough, v3 subtext/consent/multi-agent trace)
python scripts/eval_hci_closed_loop.py

# Live bilingual naturalness evaluation & Single-Prompt vs. Multi-Agent ablation (consumes external model quota)
python scripts/eval_live_naturalness.py

# Explicit online regression & 120-utterance safety suite (consumes external model quota)
python -m pytest companion/tests -m online --basetemp artifacts/pytest-online-manual

# 30-turn live streaming text latency probe
python -m companion.tools.bench --env-file .env --count 30 --output artifacts/latency.json

# Synthesize and verify the 24 fixed audio segments across the 3 short exercises
./scripts/run.ps1 audio  # or ./scripts/run.sh audio
```

Archived and reproducible evidence artifacts:

- **Closed-Loop HCI Evaluation**: [`companion/docs/evidence/HCI_CLOSED_LOOP_EVAL.md`](companion/docs/evidence/HCI_CLOSED_LOOP_EVAL.md) & [`scripts/eval_hci_closed_loop.py`](scripts/eval_hci_closed_loop.py) (7/7 suites passed, `2.59 ms` latest offline touch yield / `4.6 ms` baseline prior to speaker decay).
- **Live Bilingual Naturalness & Single-Prompt Ablation**: [`companion/docs/evidence/LIVE_NATURALNESS_AND_ABLATION.md`](companion/docs/evidence/LIVE_NATURALNESS_AND_ABLATION.md) & [`scripts/eval_live_naturalness.py`](scripts/eval_live_naturalness.py) (`9/9` live bilingual scenarios passed with `0` unintended fallbacks; Single-Prompt vs. Multi-Agent ablation: `28.6% -> 0.0%` unsolicited advice, `0.0% -> 85.7%` subtext/micro-brief grounding, `75.0% -> 100.0%` boundary/safety adherence, `1410.57 ms` vs `1475.43 ms` mean turn latency).
- **2026-11-21 Course 2.0 Benchmarks** ([`course-2.0-bench.json`](companion/docs/evidence/course-2.0-bench.json)): 22/22 multi-turn synthetic replays passed (0 timeouts; background cognition P50 `5889.1 ms` / P90 `7389.3 ms`; text emission `1.06 s` / `1062.0 ms` P50 from Core request to filtered Lane 1 text); 30 standalone streaming text probes (1st token P50 `1016.0 ms`, 1st sentence P50 `1109.5 ms`); 30 Xiaozhi loopback Opus voice probes (loopback onset `2.66 s` / `2656.0 ms` P50, `3140.0 ms` P90 from WebSocket submission to first Opus packet, 0 failures).
- **2026-11-09 Safety & Grounded Memory Checks**: [`online-regression-20261109.json`](companion/docs/evidence/online-regression-20261109.json) (120 synthetic utterances: high/watch recall `1.0`, false-high rate `0.0`, `187 ms` crisis onset from WebSocket submission to first Opus packet, `16.0 ms` stop control abort turnaround) and [`grounded-memory-20261109.json`](companion/docs/evidence/grounded-memory-20261109.json) (8 extraction boundary checks + 6/6 counterfactual premise-entailment checks).
- **Historical Baselines**: [`VALIDATION.md`](companion/docs/VALIDATION.md) and [`history/V2_IMPLEMENTATION_STATUS.md`](companion/docs/history/V2_IMPLEMENTATION_STATUS.md).

---

## 5. Configuration, Persistence & Xiaozhi ESP32-S3 Integration

Default configs reside in `companion/companion/config/` (pass `--config-dir` for deployed copies):

| Config File | Role |
| --- | --- |
| `settings.yaml` | Model routing, token/time budgets, thread pools, SQLite path, and TTS settings |
| `persona.yaml` / `stages.yaml` | Persona framing, opening/reconnect cues, closing templates, and permission prompts |
| `rules.yaml` / `risk_lexicon.yaml` | Negative-lookahead bilingual consent/refusal rules, output guards, and L1 risk lexicon |
| `cards/*.yaml` / `content_manifest.yaml` | 9 strategy card definitions, 19 literature anchors, and admission digests |
| `crisis.yaml` | Fixed crisis handoff text and audit metadata |
| `exercises/*.yaml` | 3 `< 90s` exercise scripts, inter-line pauses, and bound audio asset indices |
| `prompts/*.j2` | Jinja2 prompt templates for Talker, Risk, and background cognition roles |

### SQLite Persistence & Cleanup

The default database path is `data/companion.db` (SQLite `user_version = 2` with consistent-backup `v1 -> v2` migration; see [`V2_OPERATIONS.md`](companion/docs/V2_OPERATIONS.md)). A single active `WriterLease` coordinates writes per database. Unfinished sessions transition to end-consolidation recovery on restart, and failed end tasks can be retried offline:

```powershell
.venv/Scripts/python.exe -m companion.tools.retry_end <session_id> --env-file .env --db data/companion.db
.venv/Scripts/python.exe -m companion.tools.purge cli-local --db data/companion.db
```

In live services, `CompanionCore.purge_user(user_key)` cancels active background jobs and awaits completion before deleting user records. Always back up or delete `.db`, `-wal`, and `-shm` together.

### Xiaozhi ESP32-S3 Gateway & HTTP Control API

- **Backend API & Touch-Interrupt Contract**: See [`companion/docs/BACKEND_API_CONTRACT.md`](companion/docs/BACKEND_API_CONTRACT.md) for authenticated `/api/v1/*` endpoints (`POST /api/v1/sessions`, `POST /api/v1/sessions/{id}/turns`, `POST /api/v1/sessions/{id}/end`, `GET /api/v1/sessions/current`, `GET /api/v1/sessions/{id}`, `GET /api/v1/sessions/{id}/trace`, `POST /api/v1/sessions/{id}/interrupt`, `/preferences`, `/memories/*`, `/risk-events/*`), webhook alerts, and WebSocket `touch`/`abort` JSON frames.
- **Co-Hosting HTTP Control API with Xiaozhi**: Set `COMPANION_HTTP_API_PORT` (positive integer, plus optional `COMPANION_HTTP_API_HOST` defaulting to `127.0.0.1` and `COMPANION_HTTP_CORS_ORIGIN`) when running `./scripts/run_xiaozhi.ps1` to co-host the HTTP Control API inside `get_core()` under the same `CompanionCore` instance and single `WriterLease`.
- **Upstream Patches**: Maintained in [`xiaozhi_patch/README.md`](xiaozhi_patch/README.md) pinned to upstream commit `92337881a7b6553614b47e137a774d02bf40512f` and verified via `xiaozhi_patch/apply.py`. See [`XIAOZHI_HANDOFF.md`](companion/docs/XIAOZHI_HANDOFF.md) for device provisioning:

```powershell
./scripts/setup_xiaozhi.ps1   # Install isolated Xiaozhi runtime environment
./scripts/run_xiaozhi.ps1     # Launch Xiaozhi WebSocket gateway (ws://127.0.0.1:8000/xiaozhi/v1/)
./scripts/run.ps1 dashboard --db data/xiaozhi.db
```

---

## 6. Source Navigation & Quiet Engineering Boundary

- [`companion/companion/core/`](companion/companion/core/): `CompanionCore` (`api.py`), `TurnPipeline` (`turn_pipeline.py`), `RiskCoordinator` (`risk_coordinator.py`), `SovereigntyService` (`sovereignty.py`), `export_session_trace` (`trace.py`), `SessionRuntime` (`runtime.py`), `StateMachine` (`state_machine.py`), unified bilingual NLU (`nlu.py`), 5D emotion & subtext/trajectory (`emotion.py`), `Talker` (`talker.py`), `OutputRail` (`output_rail.py`), and silent risk guard (`risk.py`).
- [`companion/companion/cognition/`](companion/companion/cognition/): `Cognition` orchestrator (`orchestrator.py`), bounded workflows & `SurgicalPatch` (`workflows.py`), native action validation & quadruple-version CAS publisher (`publisher.py`), native `zh`/`en` role execution (`agents.py`), schemas (`models.py`), fair scheduler (`scheduler.py`), scoped boundary policy & `prompt_projection` (`policy.py`), and interaction event parser (`interaction.py`).
- [`companion/companion/content/`](companion/companion/content/): Deterministic `StrategyCatalog` (`catalog.py`) with `support_experience` feedback adaptation, admission receipts, and fixed audio binding.
- [`companion/companion/memory/`](companion/companion/memory/) & [`store/`](companion/companion/store/): `MemoryService` (`service.py`), `ConsolidationGrounder`, 8 concept clusters (`concepts.py`), SQLite `WriterLease`, and migrations.
- [`companion/companion/adapters/`](companion/companion/adapters/) & [`dashboard/`](companion/companion/dashboard/): Authenticated HTTP Control API (`http_api.py`), CLI, scenario runner, Xiaozhi WebSocket + 60 ms Opus adapter, and read-only Streamlit dashboard.
- Further architecture rationale and content admission records: [`DECISIONS.md`](companion/docs/DECISIONS.md), [`CONTENT.md`](companion/docs/CONTENT.md), and [`ARCHITECTURE_V2.md`](companion/docs/ARCHITECTURE_V2.md).

**Engineering Boundary**: This repository supports a non-clinical course prototype evaluated with synthetic suites and adult role-play. Safety screening and crisis handoff (`crisis.yaml`) operate strictly as a quiet stop-path and notification mechanism—not a medical device, therapy tool, or certified emergency service.
