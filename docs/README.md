# Kindren Public Showcase & Visual Assets Guide

The static site published from `main:/docs` presents **Kindren**, a consent-first voice companion and deterministic multi-agent backend for adolescent stress—reflecting the upgraded `main` architecture (`Blind User-Advocate` + `Affect & Subtext Analyst`, `Adaptive Strategy Planner` + `ConversationalMicroBrief`, `Pragmatic Critic` + `SurgicalPatch`, `7/7` deterministic closed-loop suites, and `9/9` live bilingual naturalness & single-prompt ablation runs), while branch `v2` preserves the initial report snapshot.

- [`docs/index.html`](index.html): Interactive public showcase following the full narrative arc—Adolescent Stress & Survey Insights ($N=20{,}690$, $N=2{,}965$, CYCRC $N=8{,}563$), Consent-First Design, One Core / Three Lanes & 9-Strategy Deliberation, 5D Contextual Emotion & Subtext Trajectory, Two Evenings with Lin walkthrough, Physical Plush Demo Stills, Live Bilingual & Closed-Loop Benchmarks, and Cross-Platform Local Setup & Quiet Engineering Boundary.
- [`docs/research-design/index.html`](research-design/index.html): Online Research & System Architecture Monograph (corresponding to [`PROJECT_RESEARCH_AND_SYSTEM_DESIGN.md`](../companion/docs/research-design/PROJECT_RESEARCH_AND_SYSTEM_DESIGN.md)).
- [`docs/showcase.html`](showcase.html): Redirect shim preserving legacy links to `./`.
- [`docs/assets/diagrams/`](assets/diagrams/): Vector `SVG` and `@2x PNG` architecture diagrams (`01-context-and-stressors` through `11-interaction-walkthroughs`).
- **Extracted Presentation & Hardware Demo Visuals (`docs/assets/ppt-*.webp`)**: Real raster visuals extracted directly from `AIAA3800_final.pptx` and converted to web-optimized WebP without upscaling or cropping (full metadata in [`image-provenance.json`](assets/image-provenance.json)):

| Asset File | Dimensions | Aspect | Source Slide | Description & Role |
| --- | --- | --- | --- | --- |
| [`ppt-hero-plush.webp`](assets/ppt-hero-plush.webp) | `1024×942` | `1.09` | Slide 1 | Hero night study desk scene: teen whispering to Kindren plush under a warm lamp |
| [`ppt-midnight-phone.webp`](assets/ppt-midnight-phone.webp) | `1248×1190` | `1.05` | Slide 3 | Glowing midnight smartphone beside open notebooks illustrating late-night screen exposure |
| [`ppt-front-render.webp`](assets/ppt-front-render.webp) | `1086×1448` | `0.75` (`3:4`) | Slide 5 | Transparent front-view studio render of the Kindren screenless plush |
| [`ppt-lin-intro.webp`](assets/ppt-lin-intro.webp) | `1080×450` | `2.40` (`12:5`) | Slide 11 | Before the conversation (Sunday 11:00 PM): Lin seated calmly with Kindren |
| [`ppt-lin-night1.webp`](assets/ppt-lin-night1.webp) | `1080×450` | `2.40` (`12:5`) | Slide 11 | Step 1/5 (Exam Night): stressed Lin venting over an open notebook |
| [`ppt-lin-boundary.webp`](assets/ppt-lin-boundary.webp) | `1080×450` | `2.40` (`12:5`) | Slide 11 | Step 2/5 (Setting a Boundary): Lin raising his hand ("Just listen. No study tips.") |
| [`ppt-lin-check.webp`](assets/ppt-lin-check.webp) | `1080×450` | `2.40` (`12:5`) | Slide 11 & 13 | Step 3/5 (Overnight Check) & Closing Vision: plush resting quietly by moonlight |
| [`ppt-lin-night2.webp`](assets/ppt-lin-night2.webp) | `1080×450` | `2.40` (`12:5`) | Slide 11 | Step 4/5 (Next Evening): Lin returning calmly to Kindren |
| [`ppt-lin-crisis.webp`](assets/ppt-lin-crisis.webp) | `1080×450` | `2.40` (`12:5`) | Slide 11 | Step 5/5 (Alternate High-Risk Turn): somber Lin reaching for phone as safety lane intervenes |
| [`ppt-demo-talking.webp`](assets/ppt-demo-talking.webp) | `568×320` | `1.78` (`~16:9`) | Slide 14 | Real video poster still (Clip 01): physical desk plush in active talking mode |
| [`ppt-demo-yield.webp`](assets/ppt-demo-yield.webp) | `1916×1080` | `1.77` (`~16:9`) | Slide 14 | Real video poster still (Clip 02): physical desk plush paused immediately on tap/stop |
| [`ppt-demo-memory.webp`](assets/ppt-demo-memory.webp) | `1916×1080` | `1.77` (`~16:9`) | Slide 14 | Real video poster still (Clip 03): physical desk plush during honest memory recall |
| [`ppt-closing-plush.webp`](assets/ppt-closing-plush.webp) | `1212×1284` | `0.94` | Slide 15 | Evening bedside nightstand render of the Kindren plush |

> Note: Slide 14 live plush demo `.mp4` videos remain in `AIAA3800_final.pptx` and are not copied into this repository; the site displays their real extracted poster stills without fake video players.

## Updating & Verifying the Site

1. After committing changes to `companion/companion/config/`, regenerate `docs/assets/project-data.json` from a clean Git commit:
   ```sh
   python scripts/build_project_site.py --revision HEAD
   ```
2. Serve `docs/` locally over `127.0.0.1` and verify desktop (`1440×900`) and mobile (`390×844`) viewports for zero console errors, zero 404s, zero horizontal overflow, and intact interactive walkthroughs:
   ```sh
   python -m http.server 8765 --bind 127.0.0.1 --directory docs
   ```
3. This directory contains only public structural metadata, real presentation visuals, and synthetic walkthroughs—never API keys, device tokens, SQLite databases, or user PII.
