"""Verify and reproduce the saved targeted-search comparison offline.

From backend/, run `python -m evals.reproduce_targeted` for the report values.
Use `--repeat1 initial` or `--repeat1 reviewed` to extract the exact judge input
answer records in their original order. No model or repository checkout is needed.
"""

import argparse
import hashlib
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from evals.grade_answers import prepare, summarize
from evals.publish import SOURCES, answer_scores, bootstrap_ci, load

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PACKET = BACKEND_ROOT / "evals/results/targeted/final"
STRATEGY = "targeted_memory_first"
RUNS = ("initial", "reviewed")


def checked_bytes(path: Path, expected_digest: str) -> bytes:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_digest:
        raise ValueError(f"Unexpected SHA-256: {path}")
    return data


def repeat_one(data: bytes) -> bytes:
    return b"".join(
        line
        for line in data.splitlines(keepends=True)
        if json.loads(line)["repeat"] == 1
    )


def tokens(row: dict) -> int:
    return row["input_tokens"] + row["output_tokens"]


def performance(rows: list[dict]) -> dict:
    elapsed = sorted(row["elapsed_s"] for row in rows)
    return {
        "runs": len(rows),
        "errors": sum("error" in row for row in rows),
        "answered": sum(row["answer_status"] == "answered" for row in rows),
        "routes": dict(Counter(row["route"] for row in rows)),
        "mean_total_tokens": round(statistics.mean(map(tokens, rows))),
        "median_latency_s": round(statistics.median(elapsed), 3),
        "p95_latency_s": round(elapsed[math.ceil(0.95 * len(elapsed)) - 1], 3),
        "search_budget_exhausted": sum(row["search_budget_exhausted"] for row in rows),
    }


def question_13(rows: list[dict], scores: dict, strategy: str) -> dict:
    row = next(
        row
        for row in rows
        if row["strategy"] == strategy and row["question_index"] == 13
    )
    return {
        "route": row["route"],
        "checklist_score": scores[13, strategy],
        "tokens": tokens(row),
        "latency_s": row["elapsed_s"],
        "answer": row["answer"],
        "citations": row["citations"],
    }


def verify_run(name: str, source: dict, rubric: dict) -> tuple[dict, dict, bytes]:
    directory = PACKET / name
    for filename, details in source["files"].items():
        checked_bytes(directory / filename, details["sha256"])
    graded_path = directory / "grade-summary.json"
    checked_bytes(graded_path, source["grade_summary_sha256"])
    raw_path = directory / "answers.jsonl"
    rows = load(raw_path)
    stored = load(directory / "summary.json")
    expected = {
        (question, repeat, STRATEGY)
        for question in stored["question_indices"]
        for repeat in range(1, stored["repeats"] + 1)
    }
    actual = [(r["question_index"], r["repeat"], r["strategy"]) for r in rows]
    if len(set(actual)) != len(actual) or set(actual) != expected:
        raise ValueError(f"Duplicate or missing attempts: {raw_path}")
    metrics = performance(rows)
    if any(value != stored[STRATEGY][key] for key, value in metrics.items()):
        raise ValueError(f"Performance summary does not match answers: {raw_path}")

    extracted = repeat_one(raw_path.read_bytes())
    if hashlib.sha256(extracted).hexdigest() != source["repeat_1"]["sha256"]:
        raise ValueError(
            f"Repeat-1 extraction does not match the judge input: {raw_path}"
        )
    key_path = directory / "grading-key.json"
    grades_path = directory / "grades.jsonl"
    with TemporaryDirectory(prefix="repolens-evidence-") as temp:
        scratch = Path(temp)
        repeat_path = scratch / "repeat1.jsonl"
        repeat_path.write_bytes(extracted)
        sheet, key = prepare(repeat_path, rubric, scratch, source["grading_seed"])
        checked_bytes(sheet, source["blank_grading_sheet"]["sha256"])
        checked_bytes(key, source["files"]["grading-key.json"]["sha256"])
        summary = summarize(repeat_path, grades_path, key_path)
        first_rows = load(repeat_path)
    if summary != load(graded_path):
        raise ValueError(
            f"Grade summary does not match the saved grades: {grades_path}"
        )
    scores = answer_scores(first_rows, load(key_path), load(grades_path))
    return (
        {
            "performance": metrics,
            "grade_summary": summary["strategies"][STRATEGY],
            "question_13": question_13(first_rows, scores, STRATEGY),
        },
        scores,
        extracted,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repeat1", choices=RUNS, help="Emit the original repeat-1 JSONL"
    )
    args = parser.parse_args()
    manifest = load(PACKET / "manifest.json")
    for path, digest in manifest["shared_sources"].items():
        checked_bytes(BACKEND_ROOT.parent / path, digest)
    rubric = load(BACKEND_ROOT / "evals/data/requests_rubric.json")
    if args.repeat1:
        _, _, extracted = verify_run(
            args.repeat1, manifest["targeted_runs"][args.repeat1], rubric
        )
        sys.stdout.buffer.write(extracted)
        return

    report = {}
    scores = {}
    for name in RUNS:
        report[name], scores[name], _ = verify_run(
            name, manifest["targeted_runs"][name], rubric
        )
    history = load(SOURCES["graded_results"])
    baseline_scores = answer_scores(
        history, load(SOURCES["grading_key"]), load(SOURCES["judge_grades"])
    )
    report["frozen_baseline_question_13"] = {
        strategy: question_13(history, baseline_scores, strategy)
        for strategy in ("memory_first", "cold_search")
    }
    report["reviewed_paired_checklist_differences"] = {}
    for name, reference, strategy in (
        ("initial", scores["initial"], STRATEGY),
        ("frozen_memory_first", baseline_scores, "memory_first"),
        ("frozen_cold_search", baseline_scores, "cold_search"),
    ):
        differences = [
            score - reference[question, strategy]
            for (question, _), score in scores["reviewed"].items()
        ]
        report["reviewed_paired_checklist_differences"][name] = {
            "mean_difference": round(statistics.mean(differences), 6),
            "bootstrap_95_ci": bootstrap_ci(differences),
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
