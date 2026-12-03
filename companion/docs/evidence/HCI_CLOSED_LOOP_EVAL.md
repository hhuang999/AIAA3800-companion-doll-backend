# Kindren HCI Closed-Loop Offline Evaluation Report

Deterministic offline verification run against real `CompanionCore`, `MemoryService`, `StrategyCatalog`, `StateMachine`, `Talker` / `OutputRail`, and authenticated `create_api_server` over temporary SQLite storage (using `FakeLLM` fixtures; no external LLM API calls).

- **Overall Status**: `PASSED`
- **Content Package**: `course-2.0` (`package_digest`: `aa03c6a94a1647ef44f4c8103e89f8384a85b8382de4950122f90828f611d162`)
- **SQLite Schema Version**: `user_version = 2`

## Summary Metrics

| Suite | Result | Key Measurement |
| :--- | :--- | :--- |
| 5D Contextual Emotion (ZH + EN) | `PASS` | `12/12` (100.0% exact match across negation, past, other-subject, vocal suppression/promotion) |
| Consent, Preferences & Question Budget | `PASS` | `6/6` invariants passed (`listen_only_default`, explicit ask, `max_questions_per_turn=0`) |
| Tap-to-Stop Instant Yield | `PASS` | Yielded guidance to `explore` in `3.103 ms` (`device_ack` recorded) |
| Cross-Session `support_experience` Adaptation | `PASS` | `4/4` checks passed (`prior_negative_feedback` exclusion, `+4` positive score boost) |
| Memory Sovereignty & HTTP API Isolation | `PASS` | `6/6` checks passed (401 auth, 404 cross-user isolation, edit/block/delete/purge, `/preferences`, `/trace`) |
| Two Evenings with Lin Walkthrough | `PASS` | `8/8` end-to-end transitions verified across 2 persisted sessions |

## Reproduce

```powershell
.venv/Scripts/python.exe scripts/eval_hci_closed_loop.py
```
