# Kindren HCI Closed-Loop Offline Evaluation Report

Deterministic offline verification run against real `CompanionCore`, `MemoryService`, `StrategyCatalog`, `StateMachine`, `Talker` / `OutputRail`, and authenticated `create_api_server` over temporary SQLite storage (using `FakeLLM` fixtures; no external LLM API calls).

- **Overall Status**: `PASSED`
- **Content Package**: `course-2.0` (`package_digest`: `d756d65e1f4b3733ebab559b9c07a3d3c3d56659e627379b66113c0ff7d1069a`)
- **SQLite Schema Version**: `user_version = 2`

## Summary Metrics

| Suite | Result | Key Measurement |
| :--- | :--- | :--- |
| 5D Contextual Emotion (ZH + EN) | `PASS` | `12/12` (100.0% exact match across negation, past, other-subject, vocal suppression/promotion) |
| Consent, Preferences & Question Budget | `PASS` | `6/6` invariants passed (`listen_only_default`, explicit ask, `max_questions_per_turn=0`) |
| Tap-to-Stop Instant Yield | `PASS` | Yielded guidance to `explore` in `2.59 ms` (`device_ack` recorded) |
| Cross-Session `support_experience` Adaptation | `PASS` | `4/4` checks passed (`prior_negative_feedback` exclusion, `+4` positive score boost) |
| Memory Sovereignty & HTTP API Isolation | `PASS` | `6/6` checks passed (401 auth, 404 cross-user isolation, edit/block/delete/purge, `/preferences`, `/trace`) |
| Two Evenings with Lin Walkthrough | `PASS` | `9/9` end-to-end transitions verified across 2 persisted sessions |
| v3 Subtext, Spoken Consent & Multi-Agent Trace | `PASS` | `4/4` checks passed (`subtext_cues`, `affect_trajectory`, 1-step spoken consent, `user_advocate`/`micro_brief`/`SurgicalPatch` trace) |

## Reproduce

```powershell
.venv/Scripts/python.exe scripts/eval_hci_closed_loop.py
```
