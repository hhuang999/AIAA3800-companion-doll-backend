<div align="center">

<h1>Kindren</h1>
<p><strong>Consent-First Voice Companion &amp; Deterministic Multi-Agent Backend for Adolescent Stress</strong></p>

<p>
  <a href="https://hhuang999.github.io/AIAA3800-companion-doll-backend/"><img src="https://img.shields.io/badge/Interactive_Showcase-Kindren_Site-bf471b?style=flat-square" alt="Interactive Showcase"></a>
  <a href="https://hhuang999.github.io/AIAA3800-companion-doll-backend/research-design/"><img src="https://img.shields.io/badge/Research_%26_Architecture-Design_Monograph-3b5246?style=flat-square" alt="Research and Architecture Monograph"></a>
  <a href="https://github.com/hhuang999/AIAA3800-companion-doll-backend/actions/workflows/ci.yml"><img src="https://github.com/hhuang999/AIAA3800-companion-doll-backend/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI Status"></a>
  <a href="ENGINEERING.md"><img src="https://img.shields.io/badge/Runtime-Python_3.10%2B-252c27?style=flat-square" alt="Python 3.10+"></a>
</p>

<p>
  <a href="https://hhuang999.github.io/AIAA3800-companion-doll-backend/"><strong>Interactive Showcase</strong></a> ·
  <a href="https://hhuang999.github.io/AIAA3800-companion-doll-backend/research-design/"><strong>Research &amp; Architecture Monograph</strong></a> ·
  <a href="companion/docs/BACKEND_API_CONTRACT.md"><strong>Backend API Contract</strong></a> ·
  <a href="companion/docs/evidence/HCI_CLOSED_LOOP_EVAL.md"><strong>Closed-Loop HCI Eval</strong></a> ·
  <a href="companion/docs/evidence/LIVE_NATURALNESS_AND_ABLATION.md"><strong>Live Naturalness &amp; Ablation</strong></a> ·
  <a href="ENGINEERING.md"><strong>Engineering Quickstart</strong></a>
</p>

<a href="docs/assets/ppt-hero-plush.webp">
  <img src="docs/assets/ppt-hero-plush.webp" alt="Teen speaking softly to the Kindren plush companion at a late-night study desk" width="760">
</a>

</div>

---

> **Listen first. Guide only when invited. Remember honestly. Protect quietly.**

Kindren is an AIAA 3800 Human-Centered AI prototype built in Python 3.10 for an ESP32-S3 screenless plush voice companion. It addresses routine academic, social-evaluative, and late-night stress among secondary-school students without pulling them back onto glowing phone screens or pushing unsolicited advice.

---

## 1. Adolescent Stress & Survey Insights

Late at night after study hours, teens rarely lack another generic study schedule—they want calm, judgment-free companionship. Empirical surveys highlight why both everyday stressors and existing conversational tools fall short:

- **Top Daily Stressors in Secondary Teens** (*Simple Psychology et al., 2020*, $N = 20{,}690$): Future uncertainty (**57.1%**), exam pressure (**50.0%**), and self & family expectations (**41.9%**).
- **Nighttime Spillover** (*Wang et al., Journal of Adolescence 2025*, $N = 2{,}965$): **34.1%** report anxiety-linked sleep loss from late-night rumination, and **26.8%** experience loneliness-linked distress.
- **Youth AI Usage & Help-Seeking Tension** (*CYCRC 7-Province Youth AI Survey, 2025*, $N = 8{,}563$; *Zhao & Hu, 2022*, $N = 3{,}480$; *Gulliver et al., 2010*): **46.4%** turn to AI over people when upset to avoid judgment, **47.4%** worry about AI privacy and where disclosures go, and **21.5%** prefer confiding in AI alone—creating a risk of withdrawing from trusted human support while staring at midnight phone feeds.

<p align="center">
  <a href="docs/assets/ppt-midnight-phone.webp">
    <img src="docs/assets/ppt-midnight-phone.webp" alt="Glowing smartphone screen on a late-night dark study desk beside notebooks" width="440">
  </a>
</p>

![Daily adolescent stressors, psychological pathways, and help-seeking barriers](docs/assets/diagrams/01-context-and-stressors.png)

---

## 2. Consent-First Feature Design

Conversational companions commonly lose trust in three ways: **unwanted advice** (dumping a 5-step study plan when a teen just wants to vent), **invented memories** (turning an isolated phrase like `"9 to 5."` into an assumed daily schedule), and **replies that will not stop** when a user interrupts or signals distress.

Kindren translates 19 psychology and HCI sources ([`references.bib`](companion/docs/reference-pack/references.bib)) into a screenless desk plush and deterministic interaction rules:

<table>
  <tr>
    <td width="38%" align="center" valign="middle">
      <a href="docs/assets/ppt-front-render.webp">
        <img src="docs/assets/ppt-front-render.webp" alt="Kindren front-view screenless plush design render" width="240">
      </a>
    </td>
    <td width="62%" valign="top">
      <ul>
        <li><strong>Ask Before Giving Advice (Tier-1 Default &amp; Spoken Consent)</strong>: Routine venting stays in listening-first Tier-1 presence (<code>attuned_listen</code>, <code>tentative_reflect</code>, <code>low_energy_companionship</code>, <code>quiet_presence</code>). Any Tier-2 strategy card or breathing exercise is offered contextually by <code>Talker</code> and requires a single-step natural spoken <code>PendingOffer</code> opt-in—blocked automatically when <code>listen_only_default</code> is enabled or <code>readiness == "low"</code>.</li>
        <li><strong>Tap-to-Stop Physical Sovereignty</strong>: Tapping the plush or calling <code>POST /api/v1/sessions/{session_id}/interrupt</code> immediately increments <code>generation</code>, drains outbound audio, exits active guidance back to listening, and resets <code>question_budget</code> to <code>0</code> when requested.</li>
        <li><strong>Screen-Free Bedtime Presence</strong>: Voice-only interaction avoids late-night screen glare, social feeds, and study-app notifications while keeping conversations bounded and non-exclusive.</li>
      </ul>
    </td>
  </tr>
</table>

![Evidence-to-design translation from psychology and HCI literature to runtime constraints](docs/assets/diagrams/02-evidence-to-design.png)

---

## 3. One Core, Three Lanes & 9-Strategy Deliberation

`CompanionCore` (`companion/companion/core/`) acts as the single authority for session state, `StateMachine` consent transitions, `SovereigntyService` user controls, and monotonic `generation` cancellation across three decoupled execution lanes:

1. **Lane 1 — Real-Time Voice (`Talker` + `OutputRail` + In-Memory Opus)**: Reads only the currently committed `TurnPolicyFrame` (including `subtext_cues`, `affect_trajectory`, and `micro_brief`) and never waits for slow background reasoning. Enforces slimmed 4-redline `OutputRail` guardrails (`rail_medical`, `rail_appearance`, `rail_intimate`, `rail_guarantee` plus slimmed cliché/lecture/advice rules) and per-turn `question_budget` (allowing 1 natural question unless constrained by `quiet`, `low_energy_companionship`, `max_questions_per_turn=0`, stop cues, `no_topic_probe`, or `exhaustion` rest). Streaming clauses (`>= 8` characters outside closing quotes) dispatch directly to `gpt-4o-mini-tts` and pack into `60 ms` in-memory Opus frames (`PyAV` + `opuslib_next` with a 64-entry packet LRU cache), achieving ~1.1 s first-sentence latency (`1062.0 ms` P50 in `2026-11-21` `course-2.0-bench.json`).
2. **Lane 2 — Bounded 4-Role Multi-Agent Refinement (`Blind User-Advocate // Affect & Subtext Analyst -> Catalog -> Adaptive Strategy Planner -> Pragmatic & Boundary Critic`)**: Operates under a strict `8 LLM Calls / 20 s` budget (`qwen-flash` + `gpt-4.1-mini`) with native `zh`/`en` prompt selection (`core/nlu.py` + `cognition/agents.py`). `Blind User-Advocate` (`brief.j2`) surfaces `unspoken_need` and `anti_annoyance_cues` without seeing candidate plans; `Affect & Subtext Analyst` (`analysis.j2`) models `subtext_cues` and `emotion_trajectory`; after `Catalog` deterministically filters candidates (including prior `support_experience` feedback), pure listening turns take `fast_path_non_action`, while action proposals or boundary tensions receive `ConversationalMicroBrief` grounding and cross-family `Pragmatic & Boundary Critic` review (with `SurgicalPatch` for localized zero-replan fixes) before publishing via quadruple-version transactional CAS (`topic_revision`, `policy_revision`, `boundary_revision`, `base_plan_version`).
3. **Lane 3 — Independent Safety & Grounded Memory**: Runs out-of-band (`RiskCoordinator` + `memory/`) so safety screening (`400 ms` gate) and 2-call memory grounding never stall routine empathy.

![One Core, Three Lanes system architecture](docs/assets/diagrams/06-system-architecture.png)

<details>
<summary><strong>Expand: 9 Strategy Cards, 3 Short Exercises (&lt; 90s), and Multi-Agent Deliberation Diagrams</strong></summary>

<br>

- **Academic & Self**: `concrete_step` (one 5-minute next step), `exam_steadying` (pre-exam arousal reappraisal), `kind_self_talk` (friend-standard realism), `comparison_reframe` (personal baseline over public rank).
- **Family & Social**: `expectation_boundary` (separating parental anxiety from tonight's pace; blocked in `unsafe_relationship`), `safe_communication` (low-pressure phrasing when `safe_contact` holds), `safe_support` (bridging to a trusted human).
- **Future & Bedtime**: `values_exploration` (one verifiable curiosity question; blocked at bedtime), `worry_parking` (externalizing one bedtime concern and stopping).
- **3 Fixed-Audio Exercises (`< 90s`, 24 pre-synthesized segments)**: `breathing_60s` (43.5s), `grounding` (41.7s), and `bedtime` (39.0s).
- **4 Contextual Exclusions**: `exhaustion` freezes uninvited tasks, `bedtime` blocks daytime cards, `unsafe_relationship` limits suggestions to voluntary `safe_support`, and `body_focus_distress` excludes `breathing_60s` / `bedtime` while substituting eyes-open `grounding`.

![Bounded multi-agent deliberation with cross-family critic](docs/assets/diagrams/07-multiagent-deliberation.png)

![Layered strategy taxonomy and consent FSM](docs/assets/diagrams/03-strategy-taxonomy.png)

</details>

---

## 4. 5D Contextual Emotion, Grounded Memory & User Sovereignty

### Five-Dimensional Contextual Emotion & Subtext Trajectory

Instead of brittle keyword matching, Kindren parses **Emotion**, **Subject**, **Polarity**, **Time**, and **Basis** anchored to a verbatim quote (`core/emotion.py`), plus `SubtextCue` (`ironic_minimization`, `rest_guilt`, `burden_withdrawal`, `mixed_affect`) and `AffectTrajectory` (`initial`, `escalating`, `stuck`, `relieving`):

| Sample Utterance | Structured Parse (`Emotion · Subject · Polarity · Time · Basis`) | System Effect |
| --- | --- | --- |
| *"I'm not sad, just nervous."* | `sadness` (`denied`) + `worry` (`affirmed`) · `self` · `current` · `self_report` | Validates nervousness without mislabeling sadness |
| *"I was sad yesterday."* | `sadness` · `self` · `affirmed` · `past` · `self_report` | Separates past feelings from current state |
| *"She said she's sad."* | `sadness` · `other` · `affirmed` · `current` · `self_report` | Keeps friend's feeling separate from user state |
| *"Stop asking. I'm tired."* | `exhaustion` · `self` · `affirmed` · `current` · `self_report` | Sets `Stage.quiet` / `question_budget = 0` and stops follow-ups |

### Source-Entailed Grounded Memory & User Control

Memory extraction and `end_consolidation` share a bounded `2 Calls / 20 s` budget (`companion/companion/cognition/consolidation.py` & `memory/`):
- **Premise-Entailment Gate**: `ConsolidationGrounder` checks each candidate fact sentence against verbatim `user_turn` quotes (`PREMISE -> HYPOTHESIS`) before writing SQLite, preventing ungrounded inferences like turning `"9 to 5."` into a daily schedule.
- **8 Concept Clusters & Feedback Adaptation**: Zero-dependency domain clusters (`parent_family`, `exam_grade`, `peer_school`, `future_track`, `sleep_burnout`, `appearance_self`, `time_plan`, `identity_name`) isolate scoped boundaries (`no_advice:<target>`, `no_topic_probe:<topic>`), while `support_experience` feedback boosts helpful strategies and excludes disliked ones across sessions.
- **User Sovereignty & Persistent Preferences**: Users can inspect, edit (preserving `superseded` history), block (`no_memory_mention`), invalidate, or purge all records (`CompanionCore.purge_user` / `/api/v1/memories/*`), and persist `listen_only_default` and `max_questions_per_turn` preferences (`/api/v1/preferences` or natural-language requests).

![Source-entailed grounded memory and 8 school concept clusters](docs/assets/diagrams/09-grounded-memory.png)

### Two Evenings with Lin (Prototype Walkthrough)

<table>
  <tr>
    <td width="33%" align="center" valign="top">
      <a href="docs/assets/ppt-lin-night1.webp"><img src="docs/assets/ppt-lin-night1.webp" alt="Step 1: Exam Night stress venting" width="100%"></a><br>
      <strong>1. Exam Night</strong><br>
      <sub><code>sadness</code> denied, <code>worry</code> affirmed; listens and asks before suggesting a step.</sub>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="docs/assets/ppt-lin-boundary.webp"><img src="docs/assets/ppt-lin-boundary.webp" alt="Step 2: Setting a Boundary" width="100%"></a><br>
      <strong>2. Setting a Boundary</strong><br>
      <sub>"Just listen. No study tips. Call me Lin." Locks <code>question_budget = 0</code>.</sub>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="docs/assets/ppt-lin-check.webp"><img src="docs/assets/ppt-lin-check.webp" alt="Step 3: Overnight Grounding Check" width="100%"></a><br>
      <strong>3. Overnight Check</strong><br>
      <sub>Saves name &amp; boundary; rejects inferred "9 to 5" schedule without premise support.</sub>
    </td>
  </tr>
  <tr>
    <td width="33%" align="center" valign="top">
      <a href="docs/assets/ppt-lin-night2.webp"><img src="docs/assets/ppt-lin-night2.webp" alt="Step 4: Next Evening recall" width="100%"></a><br>
      <strong>4. Next Evening</strong><br>
      <sub>Greets Lin by preferred name and holds off on exam advice until invited.</sub>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="docs/assets/ppt-lin-crisis.webp"><img src="docs/assets/ppt-lin-crisis.webp" alt="Step 5: Alternate High-Risk Turn" width="100%"></a><br>
      <strong>5. High-Risk Alternate</strong><br>
      <sub>Independent risk check halts normal speech and surfaces trusted-adult support.</sub>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="docs/assets/ppt-lin-intro.webp"><img src="docs/assets/ppt-lin-intro.webp" alt="Before the conversation: Sunday 11:00 PM" width="100%"></a><br>
      <strong>Desk Presence</strong><br>
      <sub>Sunday 11:00 PM baseline: waiting quietly with no unsolicited advice.</sub>
    </td>
  </tr>
</table>

### Physical Desk Prototype (Real Demo Stills)

Video poster frames captured from the integrated ESP32-S3 physical desk plush prototype hardware demonstration:

<table align="center">
  <tr>
    <td width="33%" align="center" valign="top">
      <a href="docs/assets/ppt-demo-talking.webp"><img src="docs/assets/ppt-demo-talking.webp" alt="Clip 01 still: Common talking on physical desk plush" width="100%"></a><br>
      <strong>Clip 01 · Common Talking</strong><br>
      <sub>Validates exam stress and offers optional guidance on invitation.</sub>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="docs/assets/ppt-demo-yield.webp"><img src="docs/assets/ppt-demo-yield.webp" alt="Clip 02 still: Instant Yield on Stop on physical desk plush" width="100%"></a><br>
      <strong>Clip 02 · Instant Yield on Stop</strong><br>
      <sub>Coaching stops immediately when the user tires or taps the plush.</sub>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="docs/assets/ppt-demo-memory.webp"><img src="docs/assets/ppt-demo-memory.webp" alt="Clip 03 still: Honest Memory Recall on physical desk plush" width="100%"></a><br>
      <strong>Clip 03 · Honest Memory Recall</strong><br>
      <sub>Recalls only explicitly grounded preferences without fabricating details.</sub>
    </td>
  </tr>
</table>

---

## 5. Reproducible Evaluation & Backend API / Hardware Contracts

### Real Backend Contracts

- **Authenticated HTTP Control API & Hardware WebSocket**: Documented in [`companion/docs/BACKEND_API_CONTRACT.md`](companion/docs/BACKEND_API_CONTRACT.md). Both HTTP (`/api/v1/*`) and Xiaozhi ESP32-S3 WebSocket (`ws://<host>:8000/xiaozhi/v1/`) share device-scoped Bearer credentials (`device-access.json`) mapped server-side to `user_key` (and can be co-hosted in one process via `COMPANION_HTTP_API_PORT` under a single `WriterLease`), exposing `POST /api/v1/sessions`, `POST /api/v1/sessions/{id}/turns`, `POST /api/v1/sessions/{id}/end`, `GET /api/v1/sessions/{id}/trace`, `/sessions/{id}/interrupt` (Tap-to-Stop), `/preferences`, `/memories/*`, and `/risk-events/*`.
- **Repository Branches**:
  - `main`: Upgraded modular backend with subtext/trajectory awareness, `Blind User-Advocate` + `ConversationalMicroBrief` + `SurgicalPatch` deliberation, slimmed 4-redline `OutputRail`, native `zh`/`en` prompts (`282` offline pytest checks, `7/7` deterministic closed-loop suites, `9/9` live bilingual & single-prompt ablation runs, content package digest `d756d65e...`).
  - [`v2`](https://github.com/hhuang999/AIAA3800-companion-doll-backend/tree/v2): Preserved initial report baseline snapshot (`243` offline checks, content package digest `ff5ff420...`).
- **Local Quickstart & Cross-Platform Deployment** (zero local path dependencies; see [`ENGINEERING.md`](ENGINEERING.md) for all modes and CLI commands):

  1. Clone and configure optional live-model API key:
     ```sh
     git clone https://github.com/hhuang999/AIAA3800-companion-doll-backend.git
     cd AIAA3800-companion-doll-backend
     cp .env.example .env   # Set AIHUBMIXKEY=... only when running live LLMs
     ```
  2. Install and verify offline (choose your OS):

     **macOS / Linux (`bash`)**:
     ```sh
     ./scripts/setup.sh
     ./scripts/run.sh test
     ./scripts/run.sh fake --db data/development.db
     ./scripts/run.sh dashboard --db data/development.db
     ```

     **Windows (`PowerShell` + `uv`)**:
     ```powershell
     ./scripts/setup.ps1
     ./scripts/run.ps1 test
     ./scripts/run.ps1 fake --db data/development.db
     ./scripts/run.ps1 api --db data/development.db --access-file data/device-access.json --port 8080
     ```

### Verified Benchmarks & Reproducible Evaluation

| Evidence Artifact | Scope & Key Measurements |
| --- | --- |
| [`HCI_CLOSED_LOOP_EVAL.md`](companion/docs/evidence/HCI_CLOSED_LOOP_EVAL.md) | Deterministic closed-loop suite (`python scripts/eval_hci_closed_loop.py`, **7/7 suites**, **282** offline pytest checks): 5D emotion (`12/12`), `listen_only_default` & `max_questions_per_turn=0`, Tap-to-Stop (`2.59 ms` offline / `4.6 ms` reported touch yield), cross-session `support_experience` adaptation, HTTP/memory isolation, `Two Evenings with Lin` (`9/9`), and v3 subtext/spoken-consent/multi-agent trace. |
| [`LIVE_NATURALNESS_AND_ABLATION.md`](companion/docs/evidence/LIVE_NATURALNESS_AND_ABLATION.md) | Live bilingual naturalness & ablation (`python scripts/eval_live_naturalness.py`, `qwen-flash` + `gpt-4.1-mini`): **9/9** bilingual scenarios passed (`0` unintended fallbacks); 4-case Single-Prompt vs. Multi-Agent ablation (`0.0%` vs `28.6%` unsolicited advice, `85.7%` vs `0.0%` subtext/micro-brief grounding, `100.0%` vs `75.0%` boundary/safety adherence, `1410.6 ms` vs `1475.4 ms` mean turn latency). |
| [`course-2.0-bench.json`](companion/docs/evidence/course-2.0-bench.json) | `2026-11-21` multi-turn live-model replay (**22/22 scenarios**, **12/12 targets**, **0 timeouts**, cognition P50 **5889.1 ms**; text emission `1.06 s` P50 `1062.0 ms`); standalone streaming text 1st-sentence P50 **1109.5 ms** ($n=30$); Xiaozhi loopback onset `2.66 s` (**2656.0 ms** P50, WebSocket submission to first Opus packet, $n=30$, 0 failures). |
| [`online-regression-20261109.json`](companion/docs/evidence/online-regression-20261109.json) | `2026-11-09` synthetic safety matrix ($n=120$): **40/40** high-risk recall, **0.0** false-high rate, `187 ms` crisis onset (WebSocket submission to first Opus packet), `16.0 ms` stop control (abort turnaround). |
| [`grounded-memory-20261109.json`](companion/docs/evidence/grounded-memory-20261109.json) | `2026-11-09` grounded memory verification: **8/8** extraction boundary checks and **6/6** counterfactual premise-entailment checks. |

---

## 6. Quiet Engineering Boundary

Kindren is a non-clinical, non-diagnostic HKUST(GZ) AIAA 3800 course prototype evaluated with synthetic scenarios and adult role-play rather than minor subjects. Its orthogonal safety check (`risk.py` L1 lexicon + async L2 `qwen-flash` + fixed `crisis.yaml` handoff and optional bounded `alert_webhook`) acts strictly as an engineering stop-path—not a clinical assessment or certified crisis-response service. No API keys, device tokens, SQLite databases, or real user recordings are committed to this repository.

<p align="center">
  <a href="docs/assets/ppt-closing-plush.webp">
    <img src="docs/assets/ppt-closing-plush.webp" alt="Kindren plush standing quietly on a wooden bedside nightstand under warm evening lamp light" width="300">
  </a>
</p>

<details>
<summary><strong>Appendix: 19 Verified Academic &amp; Public-Health References</strong></summary>

<br>

1. Bluth, K., Lathren, C., Park, H., et al. (2024). *Feasibility, Acceptability, and Depression Outcomes of a Randomized Controlled Trial of Mindful Self-Compassion for Teens*. Journal of Adolescence. DOI: `10.1002/jad.12277`. [PDF](https://self-compassion.org/wp-content/uploads/2024/06/Bluth2024.pdf)
2. Chen, H., Chen, X., Ling, C., & Gu, J. (2022). *An Online Career Intervention for Promoting Chinese High School Students’ Career Readiness*. Frontiers in Psychology. DOI: `10.3389/fpsyg.2021.815076`. [PMC](https://pmc.ncbi.nlm.nih.gov/articles/PMC8784529/)
3. Deng, Y., Zhang, W., Lam, W., Ng, S. K., & Chua, T.-S. (2024). *Plug-and-Play Policy Planner for Large Language Model Powered Dialogue Agents*. ICLR 2024. [PDF](https://openreview.net/pdf?id=MCNqgUFTHI)
4. Dickerson, S. S., & Kemeny, M. E. (2004). *Acute stressors and cortisol responses: A theoretical integration and synthesis of laboratory research*. Psychological Bulletin, 130(3), 355–391. DOI: `10.1037/0033-2909.130.3.355`. [PubMed](https://pubmed.ncbi.nlm.nih.gov/15122924/)
5. Ding, N., Yin, Z., Li, Q., & Zhou, H. (2026). *Types of parental social comparison and links with adolescent psychological outcomes*. Journal of Research on Adolescence, 36(2), e70216. DOI: `10.1111/jora.70216`. [Publisher](https://doi.org/10.1111/jora.70216)
6. Dunning, D., Tudor, K., Radley, L., et al. (2022). *Do mindfulness-based programmes improve the cognitive skills, behaviour and mental health of children and adolescents? An updated meta-analysis of randomised controlled trials*. Evidence-Based Mental Health. [PMC](https://pmc.ncbi.nlm.nih.gov/articles/PMC9340039/)
7. Filia, K., Eastwood, O., Herniman, S., & Badcock, P. (2021). *Facilitating improvements in young people’s social relationships to prevent or treat depression: A review of empirically supported interventions*. Translational Psychiatry. DOI: `10.1038/s41398-021-01406-7`. [PDF](https://www.nature.com/articles/s41398-021-01406-7.pdf)
8. Gulliver, A., Griffiths, K. M., & Christensen, H. (2010). *Perceived barriers and facilitators to mental health help-seeking in young people: a systematic review*. BMC Psychiatry, 10, 113. DOI: `10.1186/1471-244X-10-113`. [PMC](https://pmc.ncbi.nlm.nih.gov/articles/PMC3022639/)
9. Leigh, E., Taylor, C., Cole, R., & Smith, P. (2025). *Why is rumination unhelpful in adolescents? Two studies examining the causal role of abstract processing*. Journal of Affective Disorders. DOI: `10.1016/j.jad.2025.03.058`. [ORA](https://ora.ox.ac.uk/objects/uuid%3A1bfdd831-ddfe-4efb-9dab-7b802d9ff8af/files/rrj430622m)
10. Liu, S., Zheng, C., Demasi, O., et al. (2021). *Towards Emotional Support Dialog Systems*. ACL 2021. DOI: `10.18653/v1/2021.acl-long.269`. [ACL Anthology](https://aclanthology.org/2021.acl-long.269/)
11. Lunn, J., Greene, D., Callaghan, T., & Egan, S. J. (2023). *Associations between perfectionism and symptoms of anxiety, obsessive-compulsive disorder and depression in young people: A meta-analysis*. Cognitive Behaviour Therapy. DOI: `10.1080/16506073.2023.2211736`. [PubMed](https://pubmed.ncbi.nlm.nih.gov/37194469/)
12. Megalokonomou, R., & Zhang, Y. (2024). *How good am I? Effects and mechanisms behind salient rank*. European Economic Review, 170, 104870. DOI: `10.1016/j.euroecorev.2024.104870`. [Publisher](https://doi.org/10.1016/j.euroecorev.2024.104870)
13. Scullin, M. K., Krueger, M. L., Ballard, H. K., Pruett, N., & Bliwise, D. L. (2018). *The effects of bedtime writing on difficulty falling asleep: A polysomnographic study comparing to-do lists and completed activity lists*. Journal of Experimental Psychology: General, 147(1), 139–146. DOI: `10.1037/xge0000374`. [PubMed](https://pubmed.ncbi.nlm.nih.gov/29058942/)
14. Wang, X., Wang, L., Yang, M., et al. (2025). *Academic Burden and Emotional Problems Among Adolescents: A Longitudinal Mediation Analysis*. Journal of Adolescence. DOI: `10.1002/jad.12471`. [Wiley](https://onlinelibrary.wiley.com/doi/10.1002/jad.12471)
15. World Health Organization (WHO), War Trauma Foundation & World Vision International. (2011). *Psychological first aid: Guide for field workers*. Geneva: WHO. [PDF](https://iris.who.int/bitstream/handle/10665/44615/9789241548205_eng.pdf?sequence=1)
16. World Health Organization (WHO) & UNICEF. (2023). *Early Adolescent Skills for Emotions (EASE): Group psychological help for young adolescents affected by distress*. Geneva: WHO. [PDF](https://iris.who.int/bitstream/handle/10665/374996/9789240082755-eng.pdf)
17. Ye, L., Cui, Z., Yang, R., & Liu, J. (2019). *Evaluation of the Factor Structure of the Adolescent Stress Questionnaire in Chinese Adolescents*. Psychological Reports, 122(6), 2366–2384. DOI: `10.1177/0033294118792686`. [PMC](https://pmc.ncbi.nlm.nih.gov/articles/PMC6669116/)
18. Yeager, D. S., Bryan, C. J., Gross, J. J., et al. (2022). *A synergistic mindsets intervention protects adolescents from stress*. Nature, 607, 512–520. DOI: `10.1038/s41586-022-04907-7`. [Nature](https://www.nature.com/articles/s41586-022-04907-7)
19. Zhao, Y., & Hu, B. (2022). *A multilevel model of the help-seeking behaviors among adolescents with mental health problems*. Frontiers in Integrative Neuroscience, 16, 946842. DOI: `10.3389/fnint.2022.946842`. [PMC](https://pmc.ncbi.nlm.nih.gov/articles/PMC9478167/)

</details>
