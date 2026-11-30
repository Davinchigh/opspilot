"""Score search and abstention on the labelled set, and choose the threshold from its dev rows.

    python -m opspilot.v2 retrieval            # report both splits and write a result file
    python -m opspilot.v2 retrieval --check    # also exit with an error if a floor is missed
    python -m opspilot.v2 retrieval --tune     # how the threshold is chosen (dev rows only)

Always uses the offline rules and no database, and runs the same grounding code as the v2 service.

top-1 and top-3 score the search alone: where the labelled section ranks for the raw question.
The abstention figures score the whole v2 flow: triage, search, draft, checks.
"""
import json
from dataclasses import asdict, replace
from pathlib import Path

from ..config import ROOT, Settings
from ..pipeline import Pipeline
from . import grounding
from .grounding import Threshold

DATASET = ROOT / "evals" / "retrieval.jsonl"
RESULT = ROOT / "evals" / "results" / "retrieval.json"
SPLITS = ("dev", "heldout")
RULES = ("score", "coverage", "both", "either")  # simplest first: ties go to the earlier rule
# Regression floors for CI, on dev rows only. The held-out split is reported and never gated, so
# nothing pushes anyone to tune against it.
FLOORS = {"top1_accuracy": 0.65, "top3_accuracy": 0.85, "out_of_scope_abstention_rate": 1.0}


def load(split: str, path: Path = DATASET) -> list[dict]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [row for row in (json.loads(line) for line in lines if line.strip()) if row["split"] == split]


def offline_pipeline(knowledge_dir: str | None = None) -> Pipeline:
    # Settings() directly: no .env file is read and no model can be called.
    settings = Settings()
    return Pipeline(replace(settings, knowledge_dir=knowledge_dir) if knowledge_dir else settings)


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def evaluate(pipeline: Pipeline, cases: list[dict], threshold: Threshold | None = None) -> dict:
    answerable = [c for c in cases if c["expected"]]
    top1 = top3 = answered_right = 0
    outside = abstained_outside = 0
    misses, wrongly_abstained, wrongly_answered, wrong_citation = [], [], [], []
    for case in cases:
        question, expected = case["question"], case["expected"]
        result = grounding.apply(pipeline.index, question, pipeline.run(question), threshold)
        if expected is None:
            outside += 1
            if result["abstained"]:
                abstained_outside += 1
            else:
                wrongly_answered.append({"id": case["id"], "question": question,
                                         "intent": result["triage"]["intent"],
                                         "cited": result["citations"], "draft": result["draft"]})
            continue
        ranked = [chunk.id for chunk, _ in pipeline.index.search(question, 3)]
        top1 += ranked[:1] == [expected]
        top3 += expected in ranked
        if ranked[:1] != [expected]:
            misses.append({"id": case["id"], "question": question, "expected": expected, "got": ranked})
        if result["abstained"]:
            wrongly_abstained.append({"id": case["id"], "question": question,
                                      "reason": result["abstain_reason"],
                                      "expected_ranked_first": ranked[:1] == [expected]})
        elif expected in result["citations"]:
            answered_right += 1
        else:
            wrong_citation.append({"id": case["id"], "question": question, "expected": expected,
                                   "intent": result["triage"]["intent"], "cited": result["citations"]})
    n = len(answerable)
    return {
        "answerable": n,
        "out_of_scope": outside,
        "scores": {
            "top1_accuracy": _rate(top1, n),
            "top3_accuracy": _rate(top3, n),
            "out_of_scope_abstention_rate": _rate(abstained_outside, outside),
            "answerable_abstention_rate": _rate(len(wrongly_abstained), n),
        },
        "counts": {
            "top1": top1, "top3": top3,
            "out_of_scope_abstained": abstained_outside,
            "answerable_abstained": len(wrongly_abstained),
            "answerable_citing_expected": answered_right,
            "answerable_answered_without_expected": len(wrong_citation),
        },
        "failures": {
            "out_of_scope_not_abstained": wrongly_answered,
            "answerable_abstained": wrongly_abstained,
            "answerable_answered_without_expected": wrong_citation,
            "top1_misses": misses,
        },
    }


# ---------------------------------------------------------------------- tuning (dev rows only)
def _cuts(values: list[float]) -> list[float]:
    """Cutoffs half way between neighbouring dev values, so no cutoff sits on a data point."""
    ordered = sorted(set(values) | {0.0})
    return [0.0] + [round((a + b) / 2, 4) for a, b in zip(ordered, ordered[1:])]


def tune(pipeline: Pipeline, cases: list[dict]) -> dict:
    """Choose the threshold. The rule, fixed before the held-out split was ever scored:

    1. As many out-of-scope dev cases as possible must abstain.
    2. Then as many answerable dev cases as possible cite the expected section.
    3. Then as few answerable dev cases as possible are answered without it.
    4. Then the simpler rule (score, coverage, both, either), then the stricter cutoffs.
    """
    if any(c["split"] != "dev" for c in cases):
        raise ValueError("the threshold is chosen from dev rows only")
    runs = [(c, pipeline.run(c["question"]), grounding.signals(pipeline.index, c["question"])) for c in cases]
    score_cuts = _cuts([s for _, _, (s, _) in runs])
    coverage_cuts = _cuts([cov for _, _, (_, cov) in runs])
    # What each case does when the threshold lets it through, and when it does not. Only the
    # threshold changes between candidates, so each case is assessed once each way.
    never = Threshold("score", score=float("inf"))
    outcomes = []
    for case, result, (score, coverage) in runs:
        open_ = grounding.assess(pipeline.index, case["question"], result, Threshold("score"))
        shut = grounding.assess(pipeline.index, case["question"], result, never)
        outcomes.append((case["expected"], score, coverage, open_ is not None, shut is not None,
                         case["expected"] in result["citations"]))
    best: dict[str, tuple] = {}
    for rule_index, rule in enumerate(RULES):
        for s in score_cuts if rule != "coverage" else [0.0]:
            for cov in coverage_cuts if rule != "score" else [0.0]:
                candidate = Threshold(rule, s, cov)
                declined = right = wrong = 0
                for expected, score, coverage, abstain_open, abstain_shut, cites in outcomes:
                    abstains = abstain_open if candidate.passes(score, coverage) else abstain_shut
                    if expected is None:
                        declined += abstains
                    elif not abstains:
                        right += cites
                        wrong += not cites
                key = (declined, right, -wrong, -rule_index, s, cov)
                if rule not in best or key > best[rule][0]:
                    best[rule] = (key, candidate)
    chosen = max(best.values(), key=lambda item: item[0])[1]
    outside = sum(1 for c in cases if c["expected"] is None)
    return {
        "chosen": asdict(chosen),
        "dev_by_rule": {rule: {**asdict(t), "out_of_scope_abstained": f"{key[0]}/{outside}",
                               "answerable_citing_expected": key[1],
                               "answerable_answered_without_expected": -key[2]}
                        for rule, (key, t) in best.items()},
    }


# ---------------------------------------------------------------------- command
def report(pipeline: Pipeline) -> dict:
    from .service import knowledge_label

    return {
        "knowledge_version": knowledge_label(pipeline.index),
        "sections": len(pipeline.index.chunks),
        "engine": "offline rules",
        "threshold": {**asdict(grounding.THRESHOLD), "chosen_from": "dev rows only"},
        "splits": {split: evaluate(pipeline, load(split)) for split in SPLITS},
    }


def check(result: dict) -> list[str]:
    scores = result["splits"]["dev"]["scores"]
    return [f"dev {name} is {scores[name]}, needs {floor}" for name, floor in FLOORS.items()
            if scores[name] is None or scores[name] < floor]


def main(check_floors: bool = False, tune_only: bool = False, out: str | None = None) -> int:
    pipeline = offline_pipeline()
    if tune_only:
        print(json.dumps(tune(pipeline, load("dev")), indent=2))
        return 0
    result = report(pipeline)
    path = Path(out) if out else RESULT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"knowledge {result['knowledge_version']} ({result['sections']} sections)")
    for split, data in result["splits"].items():
        counts, n, outside = data["counts"], data["answerable"], data["out_of_scope"]
        print(f"{split:8} top-1 {counts['top1']}/{n} ({data['scores']['top1_accuracy']})  "
              f"top-3 {counts['top3']}/{n} ({data['scores']['top3_accuracy']})  "
              f"out-of-scope abstained {counts['out_of_scope_abstained']}/{outside}  "
              f"answerable: abstained {counts['answerable_abstained']}, "
              f"cited expected {counts['answerable_citing_expected']}, "
              f"answered without it {counts['answerable_answered_without_expected']}")
        for item in data["failures"]["out_of_scope_not_abstained"]:
            print(f"  not declined: {item['id']} [{item['intent']}] {item['question']}")
    print(f"result file: {path}")
    problems = check(result) if check_floors else []
    for problem in problems:
        print("CHECK FAILED:", problem)
    return 1 if problems else 0
