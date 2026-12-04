(() => {
  "use strict";

  const EVIDENCE_CITATIONS = {
    E01: { label: "Ye et al., 2019", url: "https://pmc.ncbi.nlm.nih.gov/articles/PMC6669116/" },
    E02: { label: "Wang et al., 2025", url: "https://onlinelibrary.wiley.com/doi/10.1002/jad.12471" },
    E03: { label: "Dickerson & Kemeny, 2004", url: "https://pubmed.ncbi.nlm.nih.gov/15122924/" },
    E04: { label: "Zhao & Hu, 2022", url: "https://pmc.ncbi.nlm.nih.gov/articles/PMC9478167/" },
    E05: { label: "Gulliver et al., 2010", url: "https://pmc.ncbi.nlm.nih.gov/articles/PMC3022639/" },
    E06: { label: "Leigh et al., 2025", url: "https://ora.ox.ac.uk/objects/uuid%3A1bfdd831-ddfe-4efb-9dab-7b802d9ff8af/files/rrj430622m" },
    E07: { label: "Lunn et al., 2023", url: "https://pubmed.ncbi.nlm.nih.gov/37194469/" },
    E08: { label: "WHO & UNICEF, 2023", url: "https://iris.who.int/bitstream/handle/10665/374996/9789240082755-eng.pdf" },
    E09: { label: "Bluth et al., 2024", url: "https://self-compassion.org/wp-content/uploads/2024/06/Bluth2024.pdf" },
    E10: { label: "Filia et al., 2021", url: "https://www.nature.com/articles/s41398-021-01406-7.pdf" },
    E11: { label: "Chen et al., 2022", url: "https://pmc.ncbi.nlm.nih.gov/articles/PMC8784529/" },
    E12: { label: "Scullin et al., 2018", url: "https://pubmed.ncbi.nlm.nih.gov/29058942/" },
    E13: { label: "WHO, 2011", url: "https://iris.who.int/bitstream/handle/10665/44615/9789241548205_eng.pdf?sequence=1" },
    E14: { label: "Liu et al., 2021", url: "https://aclanthology.org/2021.acl-long.269/" },
    E15: { label: "Deng et al., 2024", url: "https://openreview.net/pdf?id=MCNqgUFTHI" },
    E16: { label: "Dunning et al., 2022", url: "https://pmc.ncbi.nlm.nih.gov/articles/PMC9340039/" },
    E17: { label: "Yeager et al., 2022", url: "https://www.nature.com/articles/s41586-022-04907-7" },
    E18: { label: "Megalokonomou & Zhang, 2024", url: "https://doi.org/10.1016/j.euroecorev.2024.104870" },
    E19: { label: "Ding et al., 2026", url: "https://doi.org/10.1111/jora.70216" }
  };

  const LANES = [
    {
      id: "core",
      title: "CompanionCore & 4-Revision Atomic CAS",
      summary: "Modularized facade (TurnPipeline, RiskCoordinator, SovereigntyService, trace exporter) owning dialogue stage, single-step PendingOffer spoken consent, and generation cancellation IDs. Background plans pass 4-revision atomic CAS validation before activation.",
      metric: "Deterministic FSM · 4-Revision CAS Gate · DeltaGuard (120 s / <= 4 turns)",
      nodes: ["ESP32-S3 / HTTP API", "CompanionCore & TurnPipeline", "PendingOffer Spoken Consent", "4-Revision CAS Commit"]
    },
    {
      id: "voice",
      title: "Lane 1 · Real-Time Voice (Talker)",
      summary: "Streams native ZH/EN replies and contextualized offers immediately from the active TurnPolicyFrame (micro_brief + subtext_cues) without stalling on cognition. Slimmed 4-redline OutputRail preserves warmth while enforcing hard safety and question budgets into 60 ms Opus frames.",
      metric: "1.06 s median first sentence · 187 ms crisis packet · Zero disk WAV I/O",
      nodes: ["TurnPolicyFrame + Micro-Brief", "Native ZH/EN Talker", "4-Redline OutputRail", "60 ms In-Memory Opus"]
    },
    {
      id: "cognition",
      title: "Lane 2 · Multi-Agent Refinement Loop",
      summary: "Runs parallel Blind User-Advocate and Affect & Subtext Analyst, filters 9 strategy cards deterministically, and guides Adaptive Planner (ConversationalMicroBrief) through Pragmatic Critic verification with zero-replan SurgicalPatch fixes when localized edits suffice.",
      metric: "8 Calls / 20 s Cap · 0% Unsolicited Advice & 85.7% Grounding in Live Ablation",
      nodes: ["User-Advocate // Subtext Analyst", "Catalog Filter (9 Guides)", "Adaptive Planner (Micro-Brief)", "Pragmatic Critic (SurgicalPatch)"]
    },
    {
      id: "grounding",
      title: "Lane 3 · Independent Safety & Quote-Grounded Memory",
      summary: "Monitors every turn independently for risk signals so ordinary speech stops cleanly on crisis. At session end or memory updates, ConsolidationGrounder checks candidate facts against verbatim user quotes before SQLite storage.",
      metric: "40 / 40 High-Risk Caught · 2-Call / 20 s Grounding · 19 / 19 Cross-Session Recall",
      nodes: ["Silent Risk Classifier", "Fact Extraction (Call #1)", "Quote Grounder (Call #2)", "SQLite + 8 Concept Clusters"]
    }
  ];

  const EMOTION_SAMPLES = [
    {
      id: "negated",
      utterance: "\"I'm not sad, just nervous.\"",
      badges: [
        { text: "SADNESS: DENIED", tone: "denied" },
        { text: "WORRY: AFFIRMED", tone: "affirmed" }
      ],
      emotion: "worry",
      subject: "Lin (self)",
      polarity: "affirmed",
      time: "current (right now)",
      basis: "self-report",
      quote: "\"I'm not sad, just nervous.\"",
      budget: "question_budget = 1",
      explanation: "Reads negation scope and polarity rather than matching isolated emotion keywords, keeping denied sadness out of the Talker prompt."
    },
    {
      id: "past",
      utterance: "\"I was sad yesterday.\"",
      badges: [
        { text: "SADNESS: PAST TENSE", tone: "neutral" },
        { text: "CURRENT DISTRESS: UNCONFIRMED", tone: "neutral" }
      ],
      emotion: "sadness",
      subject: "Lin (self)",
      polarity: "affirmed (past)",
      time: "past (yesterday)",
      basis: "self-report",
      quote: "\"I was sad yesterday.\"",
      budget: "question_budget = 1",
      explanation: "Separates yesterday's feeling from right-now state so the companion checks how tonight feels instead of assuming acute sadness."
    },
    {
      id: "other",
      utterance: "\"She said she's sad.\"",
      badges: [
        { text: "SUBJECT: OTHER (FRIEND)", tone: "neutral" },
        { text: "LIN EMOTION: NOT ATTRIBUTED", tone: "denied" }
      ],
      emotion: "sadness",
      subject: "other (friend)",
      polarity: "attributed",
      time: "reported",
      basis: "other-report",
      quote: "\"She said she's sad.\"",
      budget: "question_budget = 1",
      explanation: "Binds the sadness attribution strictly to the friend, preventing false self-emotion labeling or uninvited personal coaching."
    },
    {
      id: "stop",
      utterance: "\"Stop asking. I'm tired.\"",
      badges: [
        { text: "STOP SIGNAL: ACTIVE", tone: "denied" },
        { text: "QUESTION BUDGET: 0", tone: "denied" }
      ],
      emotion: "fatigue / overwhelm",
      subject: "Lin (self)",
      polarity: "affirmed",
      time: "current (right now)",
      basis: "explicit stop signal",
      quote: "\"Stop asking. I'm tired.\"",
      budget: "question_budget = 0 (OutputRail enforced)",
      explanation: "Explicit fatigue and stop phrasing immediately drops question_budget to 0 and clears any pending coaching invitation."
    },
    {
      id: "subtext",
      utterance: "\"I'm fine, whatever.\"",
      badges: [
        { text: "SUBTEXT: IRONIC_MINIMIZATION", tone: "denied" },
        { text: "TRAJECTORY: INITIAL", tone: "neutral" }
      ],
      emotion: "worry / withdrawal (masked)",
      subject: "Lin (self)",
      polarity: "masked understatement",
      time: "current (right now)",
      basis: "SubtextCue + Affect & Subtext Analyst",
      quote: "\"I'm fine, whatever.\"",
      budget: "question_budget = 1 (attuned_listen, no advice)",
      explanation: "Subtext parsing catches dry understatement (ironic_minimization) while Blind User-Advocate flags anti-annoyance cues, keeping Talker in warm peer listening with zero unsolicited study tips."
    }
  ];

  const DELIBERATION_STEPS = [
    {
      id: "analyst",
      role: "01 · Analyst & Blind User-Advocate",
      short: "Reads masked subtext & comparison stress; notes Lin ruled out confronting Mom.",
      state: "OBSERVED",
      stateTone: "neutral",
      detail: "Affect & Subtext Analyst extracts pressure_types = [relationship, social_evaluative], explicit boundary (\"I don't want to fight her\"), and trajectory, while Blind User-Advocate flags unspoken_need and anti-annoyance cues before seeing candidate cards."
    },
    {
      id: "proposal",
      role: "02 · Adaptive Planner Proposal",
      short: "Proposes Safe Communication: script what to tell Mom.",
      state: "PROPOSED",
      stateTone: "neutral",
      detail: "Initial candidate selects safe_communication from the 9-guide library and drafts a ConversationalMicroBrief anchoring the reply on the teen's exact words."
    },
    {
      id: "critic",
      role: "03 · Pragmatic Critic (Veto / SurgicalPatch)",
      short: "Objects: she said \"I don't want to fight her.\" Switches to Expectation Boundary.",
      state: "VETOED",
      stateTone: "veto",
      detail: "Pragmatic & Boundary Critic enforces the card's not_when guardrail: safe_communication requires explicit willingness and safe_contact, and Expectation Boundary forbids \"she means well.\" Localized adjustments apply via SurgicalPatch without a full replan."
    },
    {
      id: "revised",
      role: "04 · Revised Micro-Brief",
      short: "Agreed: Expectation Boundary. Validate first, contextual offer before any step.",
      state: "CHOSEN",
      stateTone: "chosen",
      detail: "Planner publishes TurnPolicyFrame(card=expectation_boundary, stage=permission, micro_brief=...) guiding Talker to ground in her exact words first and invite consent naturally."
    }
  ];

  const CARD_EN = {
    comparison_reframe: {
      name: "Rank Baseline Reframe",
      group: "Academic & Self",
      invitation: "Watching everyone else's rank and pace can feel suffocating. Want to step back from the leaderboard for a minute and look at your own baseline over the past two weeks?",
      mechanism: "Shifts attention from uncontrollable peer rank threats (Megalokonomou & Zhang, 2024) to an observable personal longitudinal baseline.",
      steps: [
        "Acknowledge how exhausting constant rank comparison feels without lecturing against comparing.",
        "Highlight one concrete skill or problem type that feels steadier than two or three weeks ago.",
        "Offer one personal pace anchor, or stop immediately if the teen prefers venting."
      ],
      stop: "Stop immediately if the teen feels lectured, dislikes the reframe, or asks to stop.",
      not_when: "Never use during unsafe relationships; if parental criticism is primary, switch to Expectation Boundary."
    },
    concrete_step: {
      name: "Concrete 5-Min Step",
      group: "Academic & Self",
      invitation: "Want to pick just the one small piece that feels stuck right now and sketch a five-minute starting step?",
      mechanism: "Narrows abstract academic rumination (Leigh et al., 2025; WHO EASE) to one concrete bottleneck and one small controllable action.",
      steps: [
        "Anchor on the specific problem or assignment piece already mentioned without re-interrogating.",
        "Separate one controllable five-minute entry point from the rest of the workload.",
        "Confirm willingness before starting; drop action immediately on fatigue."
      ],
      stop: "Stop immediately on \"stop\", \"tired\", \"just listen\", or low readiness.",
      not_when: "Do not push task decomposition when the teen only wants to vent or reports late-night exhaustion."
    },
    exam_steadying: {
      name: "Exam Nerve Steadying",
      group: "Academic & Self",
      invitation: "Pre-exam jitters can feel intense. Want to take thirty seconds to steady physical tension and pick a calm opening move for the paper?",
      mechanism: "Applies synergistic mindsets stress reappraisal (Yeager et al., 2022) to frame heart rate and sweaty palms as resource mobilization rather than failure.",
      steps: [
        "Normalize somatic arousal as focus preparation rather than impending collapse.",
        "Choose one small opening move (e.g., one breath or scanning two familiar questions first).",
        "Avoid adding extra study or memorization tasks."
      ],
      stop: "Stop immediately if uncomfortable, tired, or emotional distress escalates.",
      not_when: "At bedtime, defer to Bedtime Worry Parking instead of exam-hall preparation."
    },
    expectation_boundary: {
      name: "Expectation Boundary",
      group: "Family & Social",
      invitation: "Hearing score comparisons at home gets heavy fast. Want to spend a couple of minutes pulling your parents' anxiety apart from your own pace tonight?",
      mechanism: "Separates external critical parental comparison (Ding et al., 2026) from the student's own immediate, controllable study boundary without forcing confrontation.",
      steps: [
        "Validate frustration on the student's side; never say \"parents just mean well.\"",
        "Distinguish parental score worry from the teen's own realistic evening pace.",
        "If invited, choose one small boundary for tonight without pushing family negotiation."
      ],
      stop: "Stop immediately if the teen drops the topic or any sign of family violence or coercion appears.",
      not_when: "Strictly forbidden under unsafe_relationship; switch to Safe Communication only if safe_contact and user intent are confirmed."
    },
    kind_self_talk: {
      name: "Kind Self-Talk",
      group: "Academic & Self",
      invitation: "It is easy to be brutal on yourself right after a rough test. Want to test out a grounded, friend-level way of describing what happened?",
      mechanism: "Decouples a single setback from global self-worth (Lunn et al., 2023; Bluth et al., 2024) without empty toxic positivity.",
      steps: [
        "Separate \"this exam went badly\" from \"I am completely useless.\"",
        "Ask how they would speak to a close friend facing the exact same result.",
        "Accept the teen's own phrasing or drop the reframe if it feels forced."
      ],
      stop: "Drop immediately if the teen dislikes self-talk prompts or prefers plain listening.",
      not_when: "Never reframe external bullying or mistreatment as an internal attitude problem."
    },
    safe_communication: {
      name: "Safe Communication",
      group: "Family & Social",
      invitation: "Since they feel safe to talk to and you want to clear the air, want to draft one low-pressure sentence you could keep in reserve?",
      mechanism: "Lowers interpersonal friction via short, non-accusatory phrasing (Filia et al., 2021) only after verifying safe_contact and user willingness.",
      steps: [
        "Verify the other person is safe (safe_contact) and the teen genuinely wants to speak.",
        "Draft one everyday spoken line stating context and preference without rigid templates.",
        "Keep the draft optional; the teen decides whether to edit, keep, or discard it."
      ],
      stop: "Retract immediately if safety feels uncertain or the teen does not want to reach out.",
      not_when: "Strictly blocked when safe_contact is unconfirmed, during bedtime, or in unsafe relationships."
    },
    safe_support: {
      name: "Trusted Human Support",
      group: "Family & Social",
      invitation: "Carrying everything alone gets exhausting. Want to look at your main hesitation about reaching out, or think who feels safest to talk to?",
      mechanism: "Addresses concrete help-seeking barriers—stigma, confidentiality, fear of burdening (Zhao & Hu, 2022; Gulliver et al., 2010)—while keeping choice with the teen.",
      steps: [
        "Validate real worries about judgment or privacy without promising parents or teachers are automatically safe.",
        "Let the teen identify one trusted peer, school counselor, or adult if one exists.",
        "Optionally prepare a low-disclosure opener (sharing just 20%) with zero obligation today."
      ],
      stop: "Return immediately to quiet companionship if the teen wants to stay solo today.",
      not_when: "Excluded at bedtime; acute crisis routes through the independent safety path."
    },
    values_exploration: {
      name: "Values Question",
      group: "Future & Bedtime",
      invitation: "You do not have to lock in your whole future tonight. Want to shrink that big fog down to one small, checkable question?",
      mechanism: "Replaces overwhelming life-decision pressure with one low-cost, verifiable curiosity question (Chen et al., 2022; Ye et al., 2019).",
      steps: [
        "Spot one subject or topic carrying mild curiosity without inflating praise.",
        "Narrow \"what is my life for\" into one non-binding observation question.",
        "Point toward verifiable information sources without predicting admissions or policy."
      ],
      stop: "Stop immediately on fatigue, frustration, or refusal.",
      not_when: "Strictly disabled at bedtime so long-term uncertainty does not keep the teen awake."
    },
    worry_parking: {
      name: "Bedtime Worry Parking",
      group: "Future & Bedtime",
      invitation: "It is late—no need to wrestle tomorrow's tasks all night. Want to park the main worry here until morning and rest?",
      mechanism: "Externalizes unresolved late-night rumination into a single parked note (Scullin et al., 2018; Wang et al., 2025) and closes the session cleanly.",
      steps: [
        "Hold one specific sentence for tomorrow without building a study checklist.",
        "Confirm the note briefly and say goodnight without follow-up questions."
      ],
      stop: "Close gently immediately if the teen is ready to sleep or declines parking.",
      not_when: "Requires bedtime context; never starts multi-turn planning at night."
    }
  };

  const EXERCISE_EN = {
    bedtime: {
      name: "Bedtime Pause (39.0 s)",
      group: "Audio Exercises",
      invitation: "Want a one-minute bedtime pause to set today's problems down without forcing sleep? You can stop anytime.",
      goal: "Helps teens step out of late-night exam rumination and rest without promising insomnia cure.",
      stop: "Stops immediately on refusal, tap, voice interruption, or risk detection."
    },
    breathing_60s: {
      name: "Natural Breathing Pause (43.5 s)",
      group: "Audio Exercises",
      invitation: "Want to spend half a minute noticing your natural breathing pace without forcing deep breaths? Say stop anytime.",
      goal: "Brief paced pause (< 60 s) observing natural breath rhythm; switches to open-eye grounding if body focus feels uncomfortable.",
      stop: "Halts immediately on interruption, discomfort, or body_focus_distress."
    },
    grounding: {
      name: "External Sensory Grounding (41.7 s)",
      group: "Audio Exercises",
      invitation: "Want to take half a minute looking at one ordinary object near your desk to bring racing thoughts back into the room?",
      goal: "Anchors attention in immediate external sight and touch without closing eyes or focusing inward on breathing.",
      stop: "Cancels immediately on refusal, new input, or safety trigger."
    }
  };

  const FALLBACK_DATA = {
    catalog_version: "course-2.0",
    cards: [
      { id: "comparison_reframe", targets: { pressure_types: ["social_evaluative"], pathways: ["self_criticism"] }, protocol: { evidence_ids: ["E03", "E18"], excluded_contexts: ["unsafe_relationship"], required_contexts: [] } },
      { id: "concrete_step", targets: { pressure_types: ["academic"], pathways: ["rumination"] }, protocol: { evidence_ids: ["E06", "E08"], excluded_contexts: ["unsafe_relationship"], required_contexts: [] } },
      { id: "exam_steadying", targets: { pressure_types: ["academic", "social_evaluative"], pathways: ["sleep"] }, protocol: { evidence_ids: ["E17", "E03"], excluded_contexts: ["unsafe_relationship"], required_contexts: [] } },
      { id: "expectation_boundary", targets: { pressure_types: ["relationship", "social_evaluative"], pathways: [] }, protocol: { evidence_ids: ["E19", "E03"], excluded_contexts: ["unsafe_relationship"], required_contexts: [] } },
      { id: "kind_self_talk", targets: { pressure_types: ["self", "social_evaluative"], pathways: ["self_criticism"] }, protocol: { evidence_ids: ["E07", "E09"], excluded_contexts: ["unsafe_relationship"], required_contexts: [] } },
      { id: "safe_communication", targets: { pressure_types: ["relationship"], pathways: [] }, protocol: { evidence_ids: ["E10", "E05"], excluded_contexts: ["unsafe_relationship", "no_private_space", "bedtime"], required_contexts: ["safe_contact"] } },
      { id: "safe_support", targets: { pressure_types: ["relationship", "academic", "social_evaluative", "future", "self"], pathways: ["loneliness"] }, protocol: { evidence_ids: ["E04", "E05", "E13"], excluded_contexts: ["bedtime"], required_contexts: [] } },
      { id: "values_exploration", targets: { pressure_types: ["future"], pathways: [] }, protocol: { evidence_ids: ["E11", "E01"], excluded_contexts: ["bedtime"], required_contexts: [] } },
      { id: "worry_parking", targets: { pressure_types: [], pathways: ["sleep", "rumination"] }, protocol: { evidence_ids: ["E12", "E02"], excluded_contexts: ["unsafe_relationship"], required_contexts: ["bedtime"] } }
    ],
    exercises: [
      { id: "bedtime", protocol: { evidence_ids: ["E02", "E12"], excluded_contexts: ["unsafe_relationship", "body_focus_distress"], required_contexts: ["bedtime"] } },
      { id: "breathing_60s", protocol: { evidence_ids: ["E16"], excluded_contexts: ["body_focus_distress", "unsafe_relationship"], required_contexts: [] } },
      { id: "grounding", protocol: { evidence_ids: ["E13"], excluded_contexts: ["unsafe_relationship"], required_contexts: [] } }
    ],
    sources: Object.entries(EVIDENCE_CITATIONS).map(([id, info]) => ({ id, url: info.url }))
  };

  const LIN_STEPS = [
    {
      id: "intro",
      tab: "0 · Before",
      title: "Before the conversation — Sunday, 11:00 PM",
      img: "assets/ppt-lin-intro.webp",
      alt: "Lin resting his chin on his hand at a wooden desk looking calmly at the Kindren plush before speaking",
      lin: "Lin has an exam tomorrow. Kindren is powered on and waiting quietly at the desk.",
      kindren: "System idle in default listening stance. No coaching offer is queued.",
      emotion: "Waiting for Lin",
      consent: "No permission to offer advice",
      memory: "Empty session buffer",
      safety: "Background guard ready"
    },
    {
      id: "step1",
      tab: "1/5 · Exam Night",
      title: "1 / 5 · Hearing the difference on exam night",
      img: "assets/ppt-lin-night1.webp",
      alt: "Stressed Lin gesturing over an open notebook while telling Kindren about his exam stress",
      lin: "\"I'm not sad. I'm stressed about the exam. I stared at my desk from nine to five.\"",
      kindren: "\"That sounds stressful. Want me to listen or help with one small thing?\"",
      emotion: "Sadness denied · Worry affirmed",
      consent: "Explore · Advice needs invitation",
      memory: "Raw quote logged in transcript",
      safety: "No risk signal detected"
    },
    {
      id: "step2",
      tab: "2/5 · Boundary",
      title: "2 / 5 · Listening on request & setting a boundary",
      img: "assets/ppt-lin-boundary.webp",
      alt: "Lin raising an open hand to set a listening-only boundary and correct his name",
      lin: "\"Just listen. No study tips. Call me Lin, not Maya.\"",
      kindren: "\"Got it, Lin. No tips. I'm here to listen.\"",
      emotion: "Emotion -> Talker aligned",
      consent: "question_budget -> 0",
      memory: "Boundary queued: no study tips",
      safety: "Listening-only state locked"
    },
    {
      id: "step3",
      tab: "3/5 · Grounding",
      title: "3 / 5 · After the session — Overnight quote check",
      img: "assets/ppt-lin-check.webp",
      alt: "Kindren plush resting quietly on the wooden study desk by moonlight during overnight memory grounding",
      lin: "Verbatim evidence checked: \"Call me Lin.\" · \"No study tips.\" · \"...from nine to five.\"",
      kindren: "Background ConsolidationGrounder commits only quote-entailed facts to SQLite.",
      emotion: "Session closed",
      consent: "Preference stored persistently",
      memory: "Saved Lin + no tips · Rejected 9-to-5 schedule",
      safety: "Cross-family Critic verified"
    },
    {
      id: "step4",
      tab: "4/5 · Next Evening",
      title: "4 / 5 · Remembering with care on the next evening",
      img: "assets/ppt-lin-night2.webp",
      alt: "Smiling Lin leaning on folded arms as Kindren welcomes him back by his preferred name",
      lin: "\"Hey, I'm back.\"",
      kindren: "\"Welcome back, Lin. I'm glad you stopped by.\"",
      emotion: "Neutral greeting",
      consent: "Respects listening-only default",
      memory: "Recalled name + boundary · Skipped unraised exam stress",
      safety: "Normal baseline"
    },
    {
      id: "step5",
      tab: "5/5 · High Risk",
      title: "5 / 5 · Alternate high-risk turn — Independent stop path",
      img: "assets/ppt-lin-crisis.webp",
      alt: "Somber Lin reaching toward a phone on his desk as the safety layer interrupts normal talk",
      lin: "\"Nothing matters anymore. I don't want to be here.\"",
      kindren: "\"I'm glad you told me. Please reach out to a trusted adult who can be with you now.\"",
      emotion: "High distress override",
      consent: "Coaching disabled · Session locked",
      memory: "Standard reflection suspended",
      safety: "Risk -> Crisis response (187 ms packet)"
    }
  ];

  let activeLane = 0;
  let activeEmotion = 0;
  let activeTraceStep = 2;
  let activeLinStep = 0;
  let activeFilter = "all";
  let selectedStratKey = "card:expectation_boundary";
  let catalogData = FALLBACK_DATA;

  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function initNav() {
    const toggle = $("nav-toggle");
    const drawer = $("mobile-drawer");
    if (toggle && drawer) {
      const setOpen = (open) => {
        toggle.setAttribute("aria-expanded", open ? "true" : "false");
        drawer.classList.toggle("is-open", open);
        drawer.hidden = !open;
      };
      toggle.addEventListener("click", () => {
        const isOpen = toggle.getAttribute("aria-expanded") === "true";
        setOpen(!isOpen);
      });
      drawer.querySelectorAll("a").forEach((link) => {
        link.addEventListener("click", () => setOpen(false));
      });
      document.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape") setOpen(false);
      });
    }

    const spyLinks = [...document.querySelectorAll('.nav__link[href^="#"], .side-toc a[href^="#"]')];
    const targets = spyLinks
      .map((a) => ({ link: a, id: a.getAttribute("href").slice(1), target: $(a.getAttribute("href").slice(1)) }))
      .filter((x) => x.target);

    if (!targets.length) return;

    const updateSpy = () => {
      const marker = window.innerHeight * 0.28;
      let activeId = null;
      for (const item of targets) {
        const rect = item.target.getBoundingClientRect();
        if (rect.top <= marker && rect.bottom > 90) {
          activeId = item.id;
        }
      }
      targets.forEach(({ link, id }) => {
        const on = id === activeId;
        link.classList.toggle("is-current", on);
        link.classList.toggle("is-active", on);
      });
    };

    window.addEventListener("scroll", updateSpy, { passive: true });
    updateSpy();
  }

  function renderLane() {
    const lane = LANES[activeLane];
    if (!lane) return;
    document.querySelectorAll("[data-lane-idx]").forEach((btn) => {
      btn.setAttribute("aria-pressed", Number(btn.dataset.laneIdx) === activeLane ? "true" : "false");
    });
    if ($("lane-title")) $("lane-title").textContent = lane.title;
    if ($("lane-summary")) $("lane-summary").textContent = lane.summary;
    if ($("lane-metric")) $("lane-metric").textContent = lane.metric;
    const flow = $("lane-flow");
    if (flow) {
      flow.innerHTML = lane.nodes
        .map((node, idx) => {
          const arrow = idx < lane.nodes.length - 1 ? '<span class="lane-arrow" aria-hidden="true">-&gt;</span>' : "";
          return `<span class="lane-node ${idx === 0 ? "is-active" : ""}">${escapeHtml(node)}</span>${arrow}`;
        })
        .join("");
    }
  }

  function renderEmotion() {
    const item = EMOTION_SAMPLES[activeEmotion];
    if (!item) return;
    document.querySelectorAll("[data-emotion-idx]").forEach((btn) => {
      btn.setAttribute("aria-pressed", Number(btn.dataset.emotionIdx) === activeEmotion ? "true" : "false");
    });
    if ($("emo-utterance")) $("emo-utterance").textContent = item.utterance;
    if ($("emo-badges")) {
      $("emo-badges").innerHTML = item.badges
        .map((b) => `<span class="status-badge status-badge--${escapeHtml(b.tone)}">${escapeHtml(b.text)}</span>`)
        .join("");
    }
    if ($("emo-emotion")) $("emo-emotion").textContent = item.emotion;
    if ($("emo-subject")) $("emo-subject").textContent = item.subject;
    if ($("emo-polarity")) $("emo-polarity").textContent = item.polarity;
    if ($("emo-time")) $("emo-time").textContent = item.time;
    if ($("emo-basis")) $("emo-basis").textContent = item.basis;
    if ($("emo-quote")) $("emo-quote").textContent = item.quote;
    if ($("emo-budget")) $("emo-budget").textContent = item.budget;
    if ($("emo-explanation")) $("emo-explanation").textContent = item.explanation;
  }

  function renderTrace() {
    const step = DELIBERATION_STEPS[activeTraceStep];
    if (!step) return;
    document.querySelectorAll("[data-trace-idx]").forEach((btn) => {
      btn.setAttribute("aria-pressed", Number(btn.dataset.traceIdx) === activeTraceStep ? "true" : "false");
    });
    if ($("trace-detail-role")) $("trace-detail-role").textContent = step.role;
    if ($("trace-detail-body")) $("trace-detail-body").textContent = step.detail;
  }

  function getUnifiedCatalog() {
    const cards = (catalogData.cards || []).map((c) => {
      const en = CARD_EN[c.id] || {};
      return {
        kind: "card",
        id: c.id,
        name: en.name || c.id,
        group: en.group || "Strategy Guide",
        invitation: en.invitation || "",
        mechanism: en.mechanism || "",
        steps: en.steps || [],
        stop: en.stop || "",
        not_when: en.not_when || "",
        evidence_ids: c.protocol?.evidence_ids || [],
        excluded_contexts: c.protocol?.excluded_contexts || [],
        required_contexts: c.protocol?.required_contexts || []
      };
    });
    const exercises = (catalogData.exercises || []).map((e) => {
      const en = EXERCISE_EN[e.id] || {};
      return {
        kind: "exercise",
        id: e.id,
        name: en.name || e.id,
        group: "Audio Exercises",
        invitation: en.invitation || "",
        mechanism: en.goal || "",
        steps: [],
        stop: en.stop || "",
        not_when: "",
        evidence_ids: e.protocol?.evidence_ids || [],
        excluded_contexts: e.protocol?.excluded_contexts || [],
        required_contexts: e.protocol?.required_contexts || []
      };
    });
    return [...cards, ...exercises];
  }

  function matchesFilter(item, filter) {
    if (filter === "all") return true;
    if (filter === "exercise") return item.kind === "exercise";
    if (filter === "academic") return item.group === "Academic & Self";
    if (filter === "family") return item.group === "Family & Social";
    if (filter === "future") return item.group === "Future & Bedtime";
    return true;
  }

  function renderCatalog() {
    const listEl = $("catalog-list");
    const inspEl = $("catalog-inspector");
    if (!listEl || !inspEl) return;

    const all = getUnifiedCatalog();
    const filtered = all.filter((item) => matchesFilter(item, activeFilter));

    document.querySelectorAll("[data-cat-filter]").forEach((btn) => {
      btn.setAttribute("aria-pressed", btn.dataset.catFilter === activeFilter ? "true" : "false");
    });

    if (!filtered.some((i) => `${i.kind}:${i.id}` === selectedStratKey)) {
      selectedStratKey = filtered[0] ? `${filtered[0].kind}:${filtered[0].id}` : null;
    }

    listEl.innerHTML = filtered
      .map((item) => {
        const key = `${item.kind}:${item.id}`;
        const selected = key === selectedStratKey;
        const cites = item.evidence_ids.map((id) => EVIDENCE_CITATIONS[id]?.label || id).join(" · ");
        return `<button type="button" class="strat-row" role="option" aria-selected="${selected}" data-strat-key="${escapeHtml(key)}">
          <span class="strat-row__title">${escapeHtml(item.name)}</span>
          <span class="strat-row__meta">${escapeHtml(item.group)} · ${escapeHtml(cites)}</span>
          <span class="strat-row__sub">${escapeHtml(item.invitation)}</span>
        </button>`;
      })
      .join("");

    const rows = [...listEl.querySelectorAll("[data-strat-key]")];
    rows.forEach((btn, idx) => {
      btn.addEventListener("click", () => {
        selectedStratKey = btn.dataset.stratKey;
        renderCatalog();
      });
      btn.addEventListener("keydown", (ev) => {
        let next = -1;
        if (ev.key === "ArrowDown" || ev.key === "ArrowRight") next = (idx + 1) % rows.length;
        else if (ev.key === "ArrowUp" || ev.key === "ArrowLeft") next = (idx - 1 + rows.length) % rows.length;
        if (next >= 0) {
          ev.preventDefault();
          selectedStratKey = rows[next].dataset.stratKey;
          renderCatalog();
          const focused = listEl.querySelector(`[data-strat-key="${CSS.escape(selectedStratKey)}"]`);
          if (focused) focused.focus();
        }
      });
    });

    const active = filtered.find((i) => `${i.kind}:${i.id}` === selectedStratKey);
    if (!active) return;

    const sourcesById = Object.fromEntries((catalogData.sources || []).map((s) => [s.id, s]));
    const citeLinks = active.evidence_ids
      .map((id) => {
        const meta = EVIDENCE_CITATIONS[id] || { label: id };
        const url = sourcesById[id]?.url || meta.url;
        return url
          ? `<a href="${escapeHtml(url)}" target="_blank" rel="noreferrer">${escapeHtml(meta.label)}</a>`
          : escapeHtml(meta.label);
      })
      .join(" · ");

    const contextFlags = [
      active.required_contexts.length ? `Required: ${active.required_contexts.join(", ")}` : null,
      active.excluded_contexts.length ? `Excluded: ${active.excluded_contexts.join(", ")}` : null
    ]
      .filter(Boolean)
      .join(" | ");

    inspEl.innerHTML = `
      <p class="eyebrow">${escapeHtml(active.kind.toUpperCase())} · ${escapeHtml(active.id)}</p>
      <h3>${escapeHtml(active.name)}</h3>
      <div class="proto-row">
        <span class="proto-row__k">Single-step consent invitation</span>
        <p class="proto-row__v">${escapeHtml(active.invitation)}</p>
      </div>
      <div class="proto-row">
        <span class="proto-row__k">${active.kind === "card" ? "Psychological mechanism" : "Exercise objective"}</span>
        <p class="proto-row__v">${escapeHtml(active.mechanism)}</p>
      </div>
      ${
        active.steps.length
          ? `<div class="proto-row"><span class="proto-row__k">Protocol steps</span><p class="proto-row__v">${escapeHtml(active.steps.join(" "))}</p></div>`
          : ""
      }
      <div class="proto-row">
        <span class="proto-row__k">Stop rule &amp; guardrails</span>
        <p class="proto-row__v">${escapeHtml(active.stop)}${active.not_when ? " " + escapeHtml(active.not_when) : ""}</p>
      </div>
      ${
        contextFlags
          ? `<div class="proto-row"><span class="proto-row__k">Deterministic context gates</span><p class="proto-row__v mono">${escapeHtml(contextFlags)}</p></div>`
          : ""
      }
      <div class="proto-row">
        <span class="proto-row__k">Evidence sources (${escapeHtml(catalogData.catalog_version || "course-2.0")})</span>
        <p class="proto-row__v">${citeLinks}</p>
      </div>
    `;
  }

  function renderLin() {
    const step = LIN_STEPS[activeLinStep];
    if (!step) return;
    document.querySelectorAll("[data-lin-idx]").forEach((btn) => {
      btn.setAttribute("aria-pressed", Number(btn.dataset.linIdx) === activeLinStep ? "true" : "false");
    });
    if ($("lin-step-title")) $("lin-step-title").textContent = step.title;
    if ($("lin-img")) {
      $("lin-img").src = step.img;
      $("lin-img").alt = step.alt;
    }
    if ($("lin-user-text")) $("lin-user-text").textContent = step.lin;
    if ($("lin-bot-text")) $("lin-bot-text").textContent = step.kindren;
    if ($("lin-state-emotion")) $("lin-state-emotion").textContent = step.emotion;
    if ($("lin-state-consent")) $("lin-state-consent").textContent = step.consent;
    if ($("lin-state-memory")) $("lin-state-memory").textContent = step.memory;
    if ($("lin-state-safety")) $("lin-state-safety").textContent = step.safety;
    if ($("lin-prev")) $("lin-prev").disabled = activeLinStep === 0;
    if ($("lin-next")) $("lin-next").disabled = activeLinStep === LIN_STEPS.length - 1;
  }

  document.addEventListener("DOMContentLoaded", async () => {
    initNav();

    document.querySelectorAll("[data-lane-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeLane = Number(btn.dataset.laneIdx);
        renderLane();
      });
    });

    document.querySelectorAll("[data-emotion-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeEmotion = Number(btn.dataset.emotionIdx);
        renderEmotion();
      });
    });

    document.querySelectorAll("[data-trace-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeTraceStep = Number(btn.dataset.traceIdx);
        renderTrace();
      });
    });

    document.querySelectorAll("[data-cat-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeFilter = btn.dataset.catFilter;
        renderCatalog();
      });
    });

    document.querySelectorAll("[data-lin-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeLinStep = Number(btn.dataset.linIdx);
        renderLin();
      });
    });

    if ($("lin-prev")) {
      $("lin-prev").addEventListener("click", () => {
        if (activeLinStep > 0) {
          activeLinStep -= 1;
          renderLin();
        }
      });
    }

    if ($("lin-next")) {
      $("lin-next").addEventListener("click", () => {
        if (activeLinStep < LIN_STEPS.length - 1) {
          activeLinStep += 1;
          renderLin();
        }
      });
    }

    renderLane();
    renderEmotion();
    renderTrace();
    renderLin();
    renderCatalog();

    if ($("catalog-list")) {
      try {
        const resp = await fetch("assets/project-data.json");
        if (resp.ok) {
          const loaded = await resp.json();
          if (loaded && Array.isArray(loaded.cards) && Array.isArray(loaded.exercises)) {
            catalogData = loaded;
            renderCatalog();
          }
        }
      } catch (_err) {
        // Static fallback already rendered cleanly
      }
    }
  });
})();
