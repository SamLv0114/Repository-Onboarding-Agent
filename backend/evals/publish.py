"""Collect the committed benchmark results into the file the app displays.

Every number comes from a committed result file; the output lists each
source with its SHA-256 so a reader can trace it back. Rerun after any new
benchmark, grading or staleness run:

  python -m evals.publish            # writes data/benchmarks/requests.json
"""

import argparse
import hashlib
import json
import random
import statistics
from datetime import date
from pathlib import Path

from evals.grade_answers import summarize

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
RESULTS = BACKEND_ROOT / "evals/results"
GRADING = REPO_ROOT / "grading"
OUTPUT = BACKEND_ROOT / "data/benchmarks/requests.json"

SOURCES = {
    "benchmark_summary": RESULTS / "requests-20261130-005003-561806.summary.json",
    "graded_results": RESULTS / "requests-20261130-005003-561806-repeat1.jsonl",
    "grading_key": GRADING / "repeat1/grading-key.json",
    "judge_grades": GRADING / "repeat1/judge/grading-sheet.judge.jsonl",
    "judge_log": GRADING / "repeat1/judge/judge-log.jsonl",
    "judge_audit": GRADING / "repeat1/audit/agreement.json",
    "staleness_report": RESULTS / "staleness/requests-v2.32.5-to-v2.33.0.json",
    "staleness_labels": GRADING / "staleness-v2.33.0/score.json",
    "refreshed_memory": RESULTS / "staleness/requests-v2.33.0-refreshed.memory.json",
    "rebuilt_memory": RESULTS / "staleness/requests-v2.33.0-full.memory.json",
}
STRATEGIES = ("memory_first", "cold_search", "memory_only")


def load(path: Path):
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in text.splitlines()]
    return json.loads(text)


def bootstrap_ci(values: list[float], seed: int = 0, samples: int = 10_000):
    rng = random.Random(seed)
    means = sorted(
        statistics.mean(rng.choices(values, k=len(values))) for _ in range(samples)
    )
    return round(means[int(0.025 * samples)], 4), round(means[int(0.975 * samples)], 4)


def answer_scores(records: list[dict], key: dict, judged: list[dict]) -> dict:
    """{(question, strategy): checklist score}; abstentions score 0."""
    by_grade = {row["grade_id"]: row for row in judged}
    grade_of = {position: grade_id for grade_id, position in key["ids"].items()}
    scores = {}
    for position, record in enumerate(records):
        grade_id = grade_of.get(position)
        score = 0.0
        if grade_id:
            met = [item["met"] for item in by_grade[grade_id]["checklist"]]
            score = sum(met) / len(met)
        scores[(record["question_index"], record["strategy"])] = score
    return scores


def paired(records: list[dict], scores: dict, *, memory_hits_only: bool) -> dict:
    routes = {
        record["question_index"]: record["route"]
        for record in records
        if record["strategy"] == "memory_first"
    }
    questions = sorted(
        q for q, route in routes.items() if not memory_hits_only or route == "memory"
    )
    gaps = [scores[(q, "memory_first")] - scores[(q, "cold_search")] for q in questions]
    low, high = bootstrap_ci(gaps)
    return {
        "questions": len(questions),
        "memory_first": round(
            statistics.mean(scores[(q, "memory_first")] for q in questions), 4
        ),
        "cold_search": round(
            statistics.mean(scores[(q, "cold_search")] for q in questions), 4
        ),
        "difference": round(statistics.mean(gaps), 4),
        "ci95": [low, high],
        "memory_better": sum(gap > 0 for gap in gaps),
        "memory_worse": sum(gap < 0 for gap in gaps),
    }


def publish() -> dict:
    summary = load(SOURCES["benchmark_summary"])
    records = load(SOURCES["graded_results"])
    key = load(SOURCES["grading_key"])
    judged = load(SOURCES["judge_grades"])
    graded = summarize(
        SOURCES["graded_results"], SOURCES["judge_grades"], SOURCES["grading_key"]
    )["strategies"]
    judge_model = load(SOURCES["judge_log"])[0]["model"]
    audit = load(SOURCES["judge_audit"])
    report = load(SOURCES["staleness_report"])
    labels = load(SOURCES["staleness_labels"])
    refreshed = load(SOURCES["refreshed_memory"])["build_cost"]
    rebuilt = load(SOURCES["rebuilt_memory"])["build_cost"]
    scores = answer_scores(records, key, judged)

    strategies = {}
    for name in STRATEGIES:
        run, grade = summary[name], graded[name]
        strategies[name] = {
            "attempts": run["runs"],
            "answered": run["answered"],
            "routes": run["routes"],
            "mean_tokens": run["mean_total_tokens"],
            "median_latency_s": run["median_latency_s"],
            "p95_latency_s": run["p95_latency_s"],
            "search_budget_exhausted": run["search_budget_exhausted"],
            "accuracy": grade["checklist_accuracy"],
            "all_criteria_met": grade["all_criteria_met_rate"],
            "citation_support": grade["citation_support_rate_among_answers"],
            "graded_attempts": grade["attempted"],
        }

    status_counts = {"valid": 0, "stale": 0, "unknown": 0}
    for claim in report["claims"]:
        status_counts[claim["status"]] += 1

    def cost(build: dict) -> dict:
        return {
            "llm_calls": build["llm_calls"],
            "tokens": build["input_tokens"] + build["output_tokens"],
            "elapsed_s": build["elapsed_s"],
        }

    return {
        "repository": summary["repository"],
        "snapshot_id": summary["snapshot_id"],
        "application_commit": summary["application_commit"],
        "answer_model": summary["model"],
        "judge_model": judge_model,
        "questions": len(summary["question_indices"]),
        "repeats": summary["repeats"],
        "max_search_steps": summary["max_search_steps"],
        "published_on": date.today().isoformat(),
        "strategies": strategies,
        "memory_build": {
            "tokens": summary["build_cost"]["input_tokens"]
            + summary["build_cost"]["output_tokens"],
            "llm_calls": summary["build_cost"]["llm_calls"],
            "elapsed_s": summary["build_cost"]["elapsed_s"],
            "tokens_saved_per_question": summary["tokens_saved_per_question"],
            "break_even_questions": summary["break_even_questions"],
        },
        "accuracy_gap": {
            "all_questions": paired(records, scores, memory_hits_only=False),
            "memory_hits": paired(records, scores, memory_hits_only=True),
        },
        "judge_validation": {
            "answers": audit["answers"],
            "criteria": audit["criteria"],
            "criteria_agreement": audit["criteria_agreement"],
            "criteria_kappa": audit["criteria_kappa"],
            "citation_support_agreement": audit["citation_support_agreement"],
            "judge_minus_human_score": audit["mean_score_gap_judge_minus_human"],
        },
        "staleness": {
            "base": report["base_commit"],
            "target": report["target_commit"],
            "claims": status_counts,
            "labeled_claims": sum(
                sum(counts.values()) for counts in labels["labels"].values()
            ),
            "stale_precision": round(labels["stale_precision"], 4),
            "valid_claims_outdated": {
                name: counts["N"]
                for name, counts in labels["labels"].items()
                if name != "stale"
            },
            "valid_claims_labeled": {
                name: counts["Y"] + counts["N"]
                for name, counts in labels["labels"].items()
                if name != "stale"
            },
            "memory_error_rate": labels.get("memory_error_rate_in_sample"),
            "incremental_refresh": cost(refreshed),
            "full_rebuild": cost(rebuilt),
        },
        "sources": {
            name: {
                "path": path.relative_to(REPO_ROOT).as_posix(),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for name, path in SOURCES.items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    published = publish()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(published, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
