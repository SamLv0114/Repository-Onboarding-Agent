"""Compare repository QA strategies on SWE-QA questions at a pinned commit.

From backend/ after scripts.fetch_repos, run `python -m evals.run_memory_vs_cold`.
Each attempt records the question, answer, citations, search route and usage.
Use evals.grade_answers separately for checklist-based correctness grading.
"""

import argparse
import hashlib
import json
import math
import random
import re
import statistics
import subprocess
from collections import Counter
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import get_args

from dotenv import load_dotenv
from fastapi import HTTPException

from app.agents.qa_graph import answer_question
from app.models.memory import ArchitectureMemory, BuildCost
from app.models.qa import DEFAULT_SEARCH_STEPS, MAX_SEARCH_STEPS, QARequest, QAStrategy
from app.onboarding.explore import git_commit
from app.services.llm import model_name
from app.services.repositories import RepositoryConfig, get_memory, get_repository

BACKEND_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND_ROOT / ".env")

QUESTION_FILES = {"requests": BACKEND_ROOT / "evals/data/swe_qa_requests.jsonl"}
RESULTS_DIR = BACKEND_ROOT / "evals/results"
STRATEGIES = get_args(QAStrategy)
PYTHON_FILE = re.compile(r"[\w./-]*?(\w+\.py)\b")


def load_questions(repository_id: str, limit: int | None, seed: int) -> list[dict]:
    rows = [
        {"index": index, **json.loads(line)}
        for index, line in enumerate(
            QUESTION_FILES[repository_id].read_text(encoding="utf-8").splitlines()
        )
    ]
    if limit is not None and limit < len(rows):
        rows = sorted(random.Random(seed).sample(rows, limit), key=lambda r: r["index"])
    return rows


def has_local_changes(root: Path) -> bool:
    status = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "status",
            "--porcelain",
            "--untracked-files=all",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return bool(status.strip())


def verify_checkout(repository: RepositoryConfig, memory: ArchitectureMemory) -> str:
    """Ensure the on-disk source, committed benchmark pin, and memory agree."""
    if repository.commit is None or memory.snapshot_id != repository.commit:
        raise ValueError(
            "The memory snapshot does not match the pinned benchmark commit."
        )
    actual_commit = git_commit(repository.root)
    if actual_commit != repository.commit:
        raise ValueError(
            f"Expected {repository.commit} at {repository.root}, found "
            f"{actual_commit or 'no Git checkout'}. Run `python -m scripts.fetch_repos`."
        )
    if has_local_changes(repository.root):
        raise ValueError(f"Benchmark checkout {repository.root} has local changes.")
    return actual_commit


def file_hit(citations: list[dict], reference: str) -> bool | None:
    """Whether an answer cites a filename that the reference also mentions."""
    referenced = set(PYTHON_FILE.findall(reference))
    if not referenced:
        return None
    return any(Path(c["path"]).name in referenced for c in citations)


def attempt_order(
    questions: list[dict], strategies: tuple[str, ...], repeats: int, seed: int
) -> Iterator[tuple[int, dict, str]]:
    """Balance each question's strategy order across complete cycles of repeats."""
    rng = random.Random(seed)
    orders = [rng.sample(strategies, len(strategies)) for _ in questions]
    for repeat in range(1, repeats + 1):
        offset = (repeat - 1) % len(strategies)
        for row, order in zip(questions, orders):
            for strategy in order[offset:] + order[:offset]:
                yield repeat, row, strategy


def run_one(
    repository_id: str,
    row: dict,
    strategy: str,
    repeat: int,
    max_search_steps: int,
    claim_summaries: bool = True,
) -> dict:
    record = {
        "question_index": row["index"],
        "strategy": strategy,
        "repeat": repeat,
        "question": row["question"],
        "reference_answer": row["answer"],
    }
    try:
        response = answer_question(
            QARequest(
                repository_id=repository_id,
                question=row["question"],
                strategy=strategy,
                max_search_steps=max_search_steps,
            ),
            claim_summaries=claim_summaries,
        )
    except Exception as error:
        return {**record, "error": f"{type(error).__name__}: {error}"}
    citations = [c.model_dump(exclude={"preview"}) for c in response.citations]
    return {
        **record,
        "route": response.strategy_used,
        "answer_status": response.answer_status,
        "answer": response.answer,
        "citations": citations,
        "matched_claim_ids": response.matched_claim_ids,
        "elapsed_s": round(response.elapsed_ms / 1000, 4),
        **response.usage.model_dump(),
        "file_hit": file_hit(citations, row["answer"]),
    }


def total_tokens(record: dict) -> int:
    return record["input_tokens"] + record["output_tokens"]


def summarize(
    records: list[dict],
    build_cost: BuildCost | None,
    strategies: tuple[str, ...] = STRATEGIES,
) -> dict:
    summary = {}
    runs_by_strategy = {}
    for strategy in strategies:
        attempted = [r for r in records if r["strategy"] == strategy]
        runs = [r for r in attempted if "error" not in r]
        runs_by_strategy[strategy] = runs
        metrics = {"runs": len(runs), "errors": len(attempted) - len(runs)}
        if runs:
            hits = [r["file_hit"] for r in runs if r["file_hit"] is not None]
            latencies = sorted(r["elapsed_s"] for r in runs)
            metrics.update(
                routes=dict(Counter(r["route"] for r in runs)),
                answer_statuses=dict(Counter(r["answer_status"] for r in runs)),
                answered=sum(r["answer_status"] == "answered" for r in runs),
                file_hit_rate=round(statistics.mean(hits), 2) if hits else None,
                mean_llm_calls=round(statistics.mean(r["llm_calls"] for r in runs), 2),
                mean_tool_calls=round(
                    statistics.mean(r["tool_calls"] for r in runs), 2
                ),
                mean_input_tokens=round(
                    statistics.mean(r["input_tokens"] for r in runs)
                ),
                mean_output_tokens=round(
                    statistics.mean(r["output_tokens"] for r in runs)
                ),
                mean_total_tokens=round(statistics.mean(map(total_tokens, runs))),
                median_latency_s=round(statistics.median(latencies), 3),
                p95_latency_s=round(latencies[math.ceil(len(latencies) * 0.95) - 1], 3),
                mean_latency_s=round(statistics.mean(latencies), 3),
                search_budget_exhausted=sum(
                    r.get("search_budget_exhausted", False) for r in runs
                ),
            )
        summary[strategy] = metrics

    if build_cost is not None:
        summary["build_cost"] = build_cost.model_dump()
        cold = {
            (r["question_index"], r.get("repeat", 1)): total_tokens(r)
            for r in runs_by_strategy.get("cold_search", ())
        }
        savings = [
            cold[key] - total_tokens(r)
            for r in runs_by_strategy.get("memory_first", ())
            if (key := (r["question_index"], r.get("repeat", 1))) in cold
        ]
        if savings:
            saved = statistics.mean(savings)
            summary["tokens_saved_per_question"] = round(saved, 1)
            summary["break_even_matched_attempts"] = len(savings)
            summary["break_even_questions"] = (
                round((build_cost.input_tokens + build_cost.output_tokens) / saved, 1)
                if saved > 0
                else None
            )
    return summary


def positive_integer(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", default="requests", choices=QUESTION_FILES)
    parser.add_argument(
        "--limit", type=positive_integer, help="Random sample of N questions"
    )
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument(
        "--strategies", nargs="+", choices=STRATEGIES, default=STRATEGIES
    )
    parser.add_argument("--repeats", type=positive_integer, default=1)
    parser.add_argument(
        "--max-search-steps", type=positive_integer, default=DEFAULT_SEARCH_STEPS
    )
    parser.add_argument("--output-dir", type=Path, default=RESULTS_DIR)
    parser.add_argument(
        "--no-claim-summaries",
        dest="claim_summaries",
        action="store_false",
        help="Answer memory hits from cited source only, without claim text",
    )
    args = parser.parse_args()
    strategies = tuple(args.strategies)
    if len(set(strategies)) != len(strategies):
        parser.error("--strategies must not contain duplicates")
    if args.max_search_steps > MAX_SEARCH_STEPS:
        parser.error(f"--max-search-steps must be at most {MAX_SEARCH_STEPS}")

    repository = get_repository(args.repository)
    if not repository.memory_file.is_file():
        parser.error(f"No benchmark memory at {repository.memory_file}.")
    try:
        memory = get_memory(args.repository, repository=repository)
        snapshot = verify_checkout(repository, memory)
    except HTTPException as error:
        parser.error(str(error.detail))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    memory_digest = hashlib.sha256(repository.memory_file.read_bytes()).hexdigest()
    question_digest = hashlib.sha256(
        QUESTION_FILES[args.repository].read_bytes()
    ).hexdigest()
    questions = load_questions(args.repository, args.limit, args.seed)
    application_commit = git_commit(BACKEND_ROOT.parent)
    application_dirty = (
        has_local_changes(BACKEND_ROOT.parent) if application_commit else None
    )
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    output = args.output_dir / f"{args.repository}-{stamp}.jsonl"

    total = len(questions) * len(strategies) * args.repeats
    print(f"{total} attempts on {args.repository}@{snapshot[:12]} with {model_name()}")
    records = []
    with output.open("x", encoding="utf-8") as file:
        for index, (repeat, row, strategy) in enumerate(
            attempt_order(questions, strategies, args.repeats, args.seed), start=1
        ):
            record = run_one(
                args.repository,
                row,
                strategy,
                repeat,
                args.max_search_steps,
                args.claim_summaries,
            )
            records.append(record)
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
            file.flush()
            outcome = record.get("error") or (
                f"{record['route']}, {record['answer_status']}, "
                f"{total_tokens(record)} tokens, {record['elapsed_s']}s"
            )
            print(f"[{index}/{total}] Q{row['index']} r{repeat} {strategy}: {outcome}")

    summary = summarize(records, memory.build_cost, strategies)
    summary.update(
        repository=args.repository,
        snapshot_id=snapshot,
        model=model_name(),
        application_commit=application_commit,
        application_dirty=application_dirty,
        memory_sha256=memory_digest,
        dataset_sha256=question_digest,
        question_indices=[row["index"] for row in questions],
        strategies=strategies,
        repeats=args.repeats,
        max_search_steps=args.max_search_steps,
        claim_summaries=args.claim_summaries,
        seed=args.seed,
        results_file=output.name,
    )
    summary_file = output.with_suffix(".summary.json")
    summary_file.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    for strategy in strategies:
        metrics = summary[strategy]
        if metrics["runs"]:
            print(
                f"{strategy}: {metrics['answered']}/{metrics['runs']} answered, "
                f"{metrics['mean_total_tokens']:,} tokens per attempt, "
                f"{metrics['median_latency_s']:.3g}s median, "
                f"{metrics['search_budget_exhausted']} search limits reached."
            )
    if summary.get("break_even_questions") is not None:
        print(f"Token break-even: {summary['break_even_questions']} questions.")
    print(f"\nRuns: {output}\nSummary: {summary_file}")
    if all(
        "error" in row or row.get("answer_status") == "generation_error"
        for row in records
    ):
        parser.exit(1, "No benchmark attempts completed without an agent error.\n")


if __name__ == "__main__":
    main()
