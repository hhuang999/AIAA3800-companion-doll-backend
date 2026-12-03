import csv
from pathlib import Path

import pytest


@pytest.fixture
def evaluator(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from evaluation import memory_eval, review, run, scoring

    return run, scoring, memory_eval, review


def test_frozen_data_and_related_recordings_stay_together(evaluator):
    run, _, _, _ = evaluator
    suites = run.load_corpus()
    assert set(suites) == {
        "calendar",
        "dates",
        "dialogue",
        "end_memory",
        "grounding",
        "intent",
        "speech_chains",
        "vad",
        "voice",
    }
    clips = {case["id"]: case for case in suites["voice"]}
    for scenario in suites["speech_chains"]:
        assert (
            clips[scenario["save_clip"]]["split"]
            == clips[scenario["recall_clip"]]["split"]
            == scenario["split"]
        )
    for case in suites["calendar"]:
        assert all(action in {row[0] for row in case["events"]} for action in case["expected"])


def test_weighted_cer_exact_scoring_and_failures(evaluator):
    _, s, _, _ = evaluator
    cases = [
        s.transcription("你好，ABC。", "你好abc"),
        s.transcription("不取消", "取消"),
        s.transcription("明天", ""),
    ]
    rows = [dict(c, stage="asr_transcript") for c in cases]
    rows[-1]["error"] = "TimeoutError"
    metric = s.summary(rows)["asr_transcript"]
    assert metric["correct"] == 1 and metric["total"] == 3 and metric["errors"] == 1
    assert metric["cer"] == pytest.approx(3 / 10)
    result = s.set_check(["A", "B"], ["A", "A"])
    assert not result["passed"] and (result["tp"], result["fp"], result["fn"]) == (1, 1, 1)
    assert s.summary([dict(s.set_check([], []), stage="retrieval")])["retrieval"]["recall"] is None


def test_independent_retrieval_writes_and_user_isolation(config, evaluator):
    run, _, memory, _ = evaluator
    cases = {row["tag"]: row for row in run.load_corpus()["calendar"]}
    results = memory.calendar(config, cases["different_user"])
    assert all(r["passed"] for r in results.values())
    corrected = memory.calendar(config, cases["move_new"])
    assert corrected["scope_and_evidence"]["passed"]
    # Introduce a missing fact at the controlled input, keep gold unchanged.
    case = dict(cases["direct"], turns=["今天阳光明媚。"])
    failure = memory.calendar(config, case)
    assert not failure["event_write"]["passed"] and not failure["cross_session_retrieval"]["passed"]
    assert failure["retrieval_given_gold"]["passed"] and not failure["calendar_answer"]["passed"]


def test_baselines_require_same_cases_and_human_ratings_require_unique_raters(evaluator, tmp_path):
    run, _, _, review = evaluator
    base = {
        "dataset_sha256": "dataset",
        "scorer_sha256": "scorer",
        "split": "eval",
        "groups": ["text"],
        "timezone": "Asia/Shanghai",
        "results": [{"id": "x", "stage": "date", "passed": True}],
    }
    assert run.comparison(
        dict(base, results=[{"id": "x", "stage": "date", "passed": False}]), base
    )["regressed"] == [("date", "x")]
    with pytest.raises(ValueError):
        run.comparison(dict(base, split="dev"), base)
    with pytest.raises(ValueError):
        run.comparison(dict(base, results=[]), base)

    def sheet(name, score, rater):
        file = tmp_path / name
        with file.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["id", "dimension", "input", "sample", "rater", "score_1_to_5", "note"])
            writer.writerow(["1", "自然度", "句子", "speech/1.wav", rater, score, ""])
        return file

    template = sheet("t.csv", "", "")
    first = sheet("a.csv", 4, "A")
    second = sheet("b.csv", 3, "B")
    assert review.score(template, [template])["自然度"]["item_mean_out_of_5"] is None
    assert review.score(template, [first, second])["自然度"]["item_mean_out_of_5"] == 3.5
    with pytest.raises(ValueError):
        review.score(template, [first, first])


def test_negative_facts_and_family_attribution_are_not_inverted(evaluator):
    run, _, memory, _ = evaluator
    from evaluation.model_eval import profile_pass

    cases = {c["id"]: c for c in run.load_corpus()["end_memory"]}

    def record(key, value):
        return [{"kind": "fact_preference", "scope": "persistent", "key": key, "value": value}]

    assert profile_pass(cases["P05"], record("绘画态度", "平时并不讨厌画画"))
    assert not profile_pass(cases["P05"], record("绘画态度", "讨厌画画"))
    assert profile_pass(cases["P04"], record("班主任家乡", "厦门"))
    assert not profile_pass(cases["P04"], record("用户就读城市", "厦门"))
    assert not profile_pass(cases["P04"], record("班主任目前所在地", "厦门"))
    assert not memory.phrase_answer("你12月2日不用演讲。", ["演讲"], [])
    assert not memory.phrase_answer("没记下新的安排，但你要去排练。", [], ["排练"])
