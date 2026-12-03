"""Aggregate independently filled copies of the review sheet for one run."""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean


def load(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def score(template, sheets):
    items = {(r["id"], r["dimension"]): r for r in load(template)}
    ratings = defaultdict(dict)
    for sheet in sheets:
        for row in load(sheet):
            key = row["id"], row["dimension"]
            if key not in items or any(row[f] != items[key][f] for f in ("input", "sample")):
                raise ValueError("Sheet does not match this run")
            if not row["score_1_to_5"].strip():
                continue
            value = int(row["score_1_to_5"])
            rater = row["rater"].strip()
            if not rater or not 1 <= value <= 5 or rater in ratings[key]:
                raise ValueError("Invalid score, missing rater, or duplicate vote")
            ratings[key][rater] = value
    report = {}
    for dimension in sorted({d for _, d in items}):
        keys = [k for k in items if k[1] == dimension]
        rated = [mean(ratings[k].values()) for k in keys if ratings[k]]
        pairs = [
            abs(a - b)
            for k in keys
            for i, a in enumerate(ratings[k].values())
            for b in list(ratings[k].values())[i + 1 :]
        ]
        report[dimension] = {
            "planned_items": len(keys),
            "rated_items": len(rated),
            "item_mean_out_of_5": mean(rated) if rated else None,
            "paired_ratings": len(pairs),
            "within_one_point": sum(d <= 1 for d in pairs) / len(pairs) if pairs else None,
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("sheets", nargs="+", type=Path)
    args = parser.parse_args()
    print(json.dumps(score(args.template, args.sheets), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
