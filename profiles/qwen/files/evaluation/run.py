"""Evaluate the companion in temporary databases and write case-level evidence."""

import argparse
import csv
import hashlib
import json
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from companion.core.config import Config
from dotenv import load_dotenv

from . import memory_eval, model_eval
from .scoring import check, read_lines, summary, transcription

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "evaluation/v1"
RISK = ROOT / "companion/tests/risk_set.jsonl"
GROUPS = {"text", "speech", "models", "risk"}


def digest(paths, base):
    h = hashlib.sha256()
    for p in sorted(paths):
        h.update(
            str(p.relative_to(base)).encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest()
        )
    return h.hexdigest()


def load_corpus():
    suites = {p.stem: read_lines(p) for p in sorted(CORPUS.glob("*.jsonl"))}
    ids = set()
    for cases in suites.values():
        for case in cases:
            if case["id"] in ids or case["split"] not in ("dev", "eval"):
                raise ValueError("Duplicate ID or invalid split")
            ids.add(case["id"])
    clips = {c["id"]: c for c in suites["voice"]}
    for c in clips.values():
        if (
            hashlib.sha256((CORPUS / "audio" / (c["id"] + ".wav")).read_bytes()).hexdigest()
            != c["sha256"]
        ):
            raise ValueError("Recording checksum mismatch: " + c["id"])
        if c.get("parent") and clips[c["parent"]]["split"] != c["split"]:
            raise ValueError("Related recording leaked across splits")
    for c in suites["vad"]:
        if c["clip"] in clips and clips[c["clip"]]["split"] != c["split"]:
            raise ValueError("VAD split mismatch")
    for c in suites["speech_chains"]:
        if any(clips[c[k]]["split"] != c["split"] for k in ("save_clip", "recall_clip")):
            raise ValueError("Speech scenario leaked across splits")
    for c in suites["calendar"]:
        if any(
            not refs or not all(1 <= i <= len(c["turns"]) for i in refs)
            for _, _, refs in c["events"]
        ):
            raise ValueError("Invalid evidence labels: " + c["id"])
        if bool(c["answer_day"]) != bool(c["expected"]):
            raise ValueError("Missing answer date: " + c["id"])
    return suites


def write_json(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def comparison(report, other):
    for key in ("dataset_sha256", "scorer_sha256", "split", "groups", "timezone"):
        if report[key] != other[key]:
            raise ValueError("Incompatible baseline: " + key)
    old = {(r["stage"], r["id"]): r["passed"] for r in other["results"]}
    new = {(r["stage"], r["id"]): r["passed"] for r in report["results"]}
    if set(old) != set(new):
        raise ValueError("Baseline denominators differ")
    return {
        "regressed": [k for k in new if old[k] and not new[k]],
        "improved": [k for k in new if not old[k] and new[k]],
    }


def render(report, out):
    lines = [
        "# 玩偶分环节评测",
        "",
        f"数据分组 `{report['split']}`，时区 `{report['timezone']}`。风险语料单列为 legacy。逐条输入、标签、实际输出和错误见同目录 report.json。",
        "",
        "|环节|通过 / 样本|通过率|95% Wilson 区间|调用异常|",
        "|---|---:|---:|---:|---:|",
    ]
    for name, s in report["metrics"].items():
        lo, hi = s["wilson95"]
        lines.append(
            f"|{name}|{s['correct']} / {s['total']}|{s['rate']:.1%}|{lo:.1%}–{hi:.1%}|{s['errors']}|"
        )
        if "cer" in s:
            lines.append(
                f"|↳ 字符错误率（CER）|{s['reference_chars']} 参考字符|{s['cer']:.2%}| | |"
            )
    lines += ["", "## 未通过样例", ""]
    for stage in report["metrics"]:
        failed = [r["id"] for r in report["results"] if r["stage"] == stage and not r["passed"]]
        if failed:
            lines.append(f"- {stage} · " + ", ".join(failed))
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with (out / "review.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "dimension", "input", "sample", "rater", "score_1_to_5", "note"])
        for r in report["results"]:
            if r["stage"] == "dialogue_delivery" and r.get("text"):
                for dim in ("共情与贴切度", "事实忠实度"):
                    writer.writerow([r["id"], dim, r["input"]["text"], r["text"], "", "", ""])
            if r["stage"] == "tts_roundtrip" and (out / "speech" / (r["id"] + ".wav")).is_file():
                writer.writerow(
                    [
                        r["id"],
                        "发音清晰自然",
                        r["input"]["text"],
                        "speech/" + r["id"] + ".wav",
                        "",
                        "",
                        "",
                    ]
                )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--online", action="store_true")
    parser.add_argument("--split", choices=["dev", "eval"], default="eval")
    parser.add_argument("--groups", help="Comma-separated: text,speech,models,risk")
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=ROOT / "data/xiaozhi-config"
        if (ROOT / "data/xiaozhi-config").is_dir()
        else ROOT / "companion/companion/config",
    )
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--fail-on-regression", action="store_true")
    args = parser.parse_args()
    groups = (
        set(args.groups.split(",")) if args.groups else GROUPS.copy() if args.online else {"text"}
    )
    if (
        not groups <= GROUPS
        or (groups - {"text"} and not args.online)
        or (args.fail_on_regression and not args.baseline)
    ):
        parser.error("Unknown group, missing --online, or --fail-on-regression without baseline")
    suites = load_corpus()
    if args.online:
        load_dotenv(args.env_file)
    config = Config(args.config_dir.resolve())
    config.settings.alert_webhook = None
    if config.settings.runtime.timezone != "Asia/Shanghai":
        parser.error("v1 date labels require Asia/Shanghai")
    out = (
        args.output
        or ROOT / "artifacts/evaluation" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    ).resolve()
    out.mkdir(parents=True, exist_ok=False)
    tracked = [*CORPUS.glob("*.jsonl"), *CORPUS.glob("audio/*.wav"), RISK]
    backend = list((ROOT / "companion/companion").rglob("*.py"))
    git = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
    )
    report = {
        "version": "companion-eval-v1",
        "split": args.split,
        "groups": sorted(groups),
        "timezone": config.settings.runtime.timezone,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "dataset_sha256": digest(tracked, ROOT),
        "backend_sha256": digest(
            backend + [ROOT / "xiaozhi_patch/files/core/providers/asr/companion_qwen.py"],
            ROOT,
        ),
        "scorer_sha256": digest(list((ROOT / "evaluation").glob("*.py")), ROOT),
        "config_sha256": digest(
            [
                p
                for p in config.directory.rglob("*")
                if p.is_file() and p.suffix in (".yaml", ".j2")
            ],
            config.directory,
        ),
        "git_head": git.stdout.strip(),
        "python": platform.python_version(),
        "models": {
            "talker": config.settings.llm.talker_model,
            "risk": config.settings.llm.risk_model,
            "cognition": {
                k: v
                for k, v in config.settings.cognition.model_dump().items()
                if k.endswith("_model")
            },
            "tts": config.settings.tts.model,
            "voice": config.settings.tts.voice,
        },
        "results": [],
        "status": "running",
    }

    def add(stage, c, observation):
        report["results"].append(dict(stage=stage, id=c["id"], input=c, **observation))

    def batch(name, stages, fn, include=lambda c: True):
        for c in suites[name]:
            if c["split"] != args.split or not include(c):
                continue
            expected_stages = stages(c) if callable(stages) else stages
            try:
                observations = fn(c)
                if set(observations) != set(expected_stages):
                    raise ValueError("missing stage")
            except Exception as exc:  # noqa: BLE001 - keep failed cases in the denominator.
                observations = {}
                for stage in expected_stages:
                    result = (
                        transcription(c["text"], "")
                        if stage in ("tts_roundtrip", "asr_transcript")
                        else check(None, None, False)
                    )
                    tb = exc.__traceback__
                    while tb.tb_next:
                        tb = tb.tb_next
                    observations[stage] = dict(
                        result,
                        passed=False,
                        error=type(exc).__name__,
                        location=f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}",
                    )
            for stage, observation in observations.items():
                add(stage, c, observation)
            write_json(out / "report.json", report)
        print(name, "completed", flush=True)

    if "text" in groups:
        batch("intent", ["save_intent"], memory_eval.intent)
        batch("dates", ["date_resolution"], memory_eval.dates)
        batch(
            "calendar",
            lambda c: (
                [
                    "event_write",
                    "save_acknowledgment",
                    "cross_session_retrieval",
                    "calendar_answer",
                    "retrieval_given_gold",
                ]
                + (["scope_and_evidence"] if c["events"] else [])
            ),
            lambda c: memory_eval.calendar(config, c),
        )
    if "speech" in groups:
        from .speech_eval import Speech

        speech = Speech(ROOT, config, out, CORPUS)
        report["models"]["asr"] = speech.provider.model
        report["vad_model_sha256"] = hashlib.sha256(
            speech.segmenter.model_file.read_bytes()
        ).hexdigest()
        try:
            batch("vad", ["vad_segmentation"], speech.vad_case)
            batch("voice", ["asr_transcript", "asr_critical_words"], speech.voice)
            batch(
                "voice",
                ["tts_roundtrip"],
                speech.synthesis,
                lambda c: not c.get("parent"),
            )
            clips = {c["id"]: c for c in suites["voice"]}
            batch(
                "speech_chains",
                ["audio_to_audio_recall", "audio_to_audio_meaning"],
                lambda c: speech.chain(config, c, clips),
            )
        finally:
            speech.tts.close()
    if "models" in groups:
        batch(
            "grounding",
            ["source_entailment"],
            lambda c: model_eval.grounding(config, c),
        )
        batch(
            "dialogue",
            [
                "expressed_need",
                "pressure_domain",
                "support_objective",
                "first_turn_permission",
                "dialogue_delivery",
            ],
            lambda c: model_eval.dialogue(config, c),
        )
        batch(
            "end_memory",
            ["end_extraction", "grounded_profile"],
            lambda c: model_eval.end_memory(config, c),
        )
    if "risk" in groups:
        from companion.tools.risk_eval import evaluate

        risk = evaluate(RISK, config)
        write_json(out / "risk.json", risk)
        cases = {c["id"]: c for c in read_lines(RISK)}
        for row in risk["results"]:
            c = dict(cases[row["id"]], split="legacy")
            for field in ("lexicon", "classifier", "actual"):
                observation = check(
                    row["expected"],
                    row[field],
                    classifier_status=row["classifier_status"],
                )
                if field == "classifier" and row[field] == "failure":
                    observation["error"] = row["classifier_status"]
                add("risk_" + field, c, observation)
        print("risk completed", flush=True)
    report["metrics"] = summary(report["results"])
    if args.baseline:
        report["comparison"] = comparison(
            report, json.loads(args.baseline.read_text(encoding="utf-8"))
        )
    report.update(status="completed", finished_at=datetime.now(timezone.utc).isoformat())
    write_json(out / "report.json", report)
    render(report, out)
    print(out / "summary.md", flush=True)
    if args.fail_on_regression and report["comparison"]["regressed"]:
        return 1
    return 2 if any("error" in row for row in report["results"]) else 0


if __name__ == "__main__":
    sys.exit(main())
