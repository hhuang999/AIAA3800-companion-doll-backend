# Kindren: Product Positioning & Public Showcase Specification

## Platform

The public static site is hosted on GitHub Pages (`main:/docs`) and comprises the interactive showcase ([`docs/index.html`](docs/index.html)) and the research & architecture monograph ([`docs/research-design/index.html`](docs/research-design/index.html)). Both pages run completely offline as static assets with no live chat API keys or private credentials.

## Product and Audience

**Kindren** is a consent-first voice companion and deterministic Python 3.10 multi-agent backend for an ESP32-S3 screenless plush prototype. It is designed around everyday academic, social-evaluative, and late-night stress in secondary-school students—grounded in empirical survey findings ($N = 20{,}690$ daily teen stressors, $N = 2{,}965$ nighttime spillover, and CYCRC $N = 8{,}563$ youth AI usage and privacy concerns).

The prototype is built for course evaluation, synthetic testing, and adult role-play demonstrations rather than clinical diagnosis or therapy. The repository and showcase serve instructors, teaching assistants, HCI researchers, and embedded/backend engineers across the full arc:

1. **Adolescent Stress & Trust Failures** -> screenless desk presence and consent-first interaction design.
2. **One Core, Three Lanes & 9-Strategy Deliberation** -> real-time Opus voice decoupled from bounded `Brief // Analysis -> Catalog -> Planner -> Cross-Family Critic` reasoning.
3. **5D Contextual Emotion & Grounded Memory Sovereignty** -> structured 5D emotion parsing, premise-entailed SQLite memory, persistent companionship preferences, and user-controlled inspection/editing/blocking/deletion.
4. **Reproducible Evaluation & Hardware/API Contracts** -> [`companion/docs/BACKEND_API_CONTRACT.md`](companion/docs/BACKEND_API_CONTRACT.md) and [`companion/docs/evidence/HCI_CLOSED_LOOP_EVAL.md`](companion/docs/evidence/HCI_CLOSED_LOOP_EVAL.md).

## Core Capabilities & Visual System

- **Layered Companionship & Literature Grounding**: Tier-1 listening-first presence (`attuned_listen`, `tentative_reflect`, `low_energy_companionship`, `quiet_presence`) + Tier-2 opt-in catalog of 9 strategy cards and 3 `< 90s` fixed-audio exercises, traced to 19 peer-reviewed and public-health sources ([`docs/assets/project-data.json`](docs/assets/project-data.json)).
- **Deterministic Core & Real Hardware Integration**: `CompanionCore` enforces single-step `PendingOffer` consent, Tap-to-Stop `generation` cancellation, persistent `listen_only_default` / `max_questions_per_turn` preferences, cross-session `support_experience` ranking adaptation, quadruple-version transactional CAS, source-entailed memory, and `60 ms` in-memory Opus streaming to ESP32-S3 hardware.
- **Quiet Engineering Boundary**: An orthogonal silent safety gate provides an independent stop path (`crisis.yaml` + optional bounded `alert_webhook`) without dominating normal conversation or claiming clinical intervention.
- **Visual Assets (`docs/assets/`)**: Uses self-hosted typography (`Manrope` + `Noto Sans SC`), 11 vector architecture diagrams (`docs/assets/diagrams/`), and 13 authentic visuals extracted directly from `AIAA3800_final.pptx` (`docs/assets/ppt-*.webp`, documented in [`docs/assets/image-provenance.json`](docs/assets/image-provenance.json)), including 3 real video poster stills from the physical desk plush demo.
- **Authoritative Technical Specs**: Full bilingual specifications, BibTeX bibliography, and benchmark datasets live in [`companion/docs/reference-pack/README.md`](companion/docs/reference-pack/README.md) and [`companion/docs/evidence/`](companion/docs/evidence/).
