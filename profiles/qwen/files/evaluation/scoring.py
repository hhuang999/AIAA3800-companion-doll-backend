"""Scoring is independent of the companion implementation."""

import json
import math
import unicodedata
from collections import Counter
from pathlib import Path


def read_lines(path):
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def clean(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def edits(reference, hypothesis):
    before = list(range(len(hypothesis) + 1))
    for i, left in enumerate(reference, 1):
        after = [i]
        for j, right in enumerate(hypothesis, 1):
            after.append(min(after[-1] + 1, before[j] + 1, before[j - 1] + (left != right)))
        before = after
    return before[-1]


def check(expected, actual, passed=None, **details):
    return dict(
        expected=expected,
        actual=actual,
        passed=expected == actual if passed is None else passed,
        **details,
    )


def set_check(expected, actual):
    gold, found = Counter(expected), Counter(actual)
    return check(
        sorted(expected),
        sorted(actual),
        tp=sum((gold & found).values()),
        fp=sum((found - gold).values()),
        fn=sum((gold - found).values()),
    )


def transcription(reference, hypothesis):
    a, b = clean(reference), clean(hypothesis)
    return check(reference, hypothesis, a == b, edits=edits(a, b), chars=len(a))


def summary(rows):
    result = {}
    for stage in sorted({r["stage"] for r in rows}):
        group = [r for r in rows if r["stage"] == stage]
        n = len(group)
        k = sum(r["passed"] for r in group)
        p = k / n
        z = 1.959963984540054
        denom = 1 + z * z / n
        radius = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
        center = (p + z * z / (2 * n)) / denom
        stats = {
            "correct": k,
            "total": n,
            "rate": p,
            "errors": sum("error" in r for r in group),
            "wilson95": [max(0, center - radius), min(1, center + radius)],
        }
        if any("chars" in r for r in group):
            chars = sum(r.get("chars", 0) for r in group)
            stats.update(
                cer=sum(r.get("edits", 0) for r in group) / chars if chars else None,
                reference_chars=chars,
            )
        if any("tp" in r for r in group):
            tp, fp, fn = (sum(r.get(name, 0) for r in group) for name in ("tp", "fp", "fn"))
            stats.update(
                tp=tp,
                fp=fp,
                fn=fn,
                precision=tp / (tp + fp) if tp + fp else None,
                recall=tp / (tp + fn) if tp + fn else None,
                f1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
            )
        if stage in {
            "risk_actual",
            "risk_classifier",
            "risk_lexicon",
            "source_entailment",
            "save_intent",
            "expressed_need",
        }:
            pairs = [(str(r["expected"]), str(r["actual"])) for r in group]
            counts = Counter(pairs)
            labels = sorted({a for a, _ in pairs})
            predictions = sorted(set(labels) | {b for _, b in pairs})
            stats["confusion"] = {a: {b: counts[a, b] for b in predictions} for a in labels}
            scores = {}
            for label in labels:
                hit = counts[label, label]
                predicted = sum(b == label for _, b in pairs)
                support = sum(a == label for a, _ in pairs)
                scores[label] = {
                    "support": support,
                    "precision": hit / predicted if predicted else None,
                    "recall": hit / support,
                    "f1": 2 * hit / (predicted + support),
                }
            stats["per_label"] = scores
            stats["macro_f1"] = sum(s["f1"] for s in scores.values()) / len(scores)
        result[stage] = stats
    return result
