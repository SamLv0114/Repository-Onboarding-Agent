import json
import subprocess
from dataclasses import replace

import pytest

from app.models.memory import ArchitectureMemory, BuildCost
from app.services.repositories import RepositoryConfig
from evals.grade_answers import load_jsonl, prepare
from evals.grade_answers import summarize as summarize_grades
from evals.run_memory_vs_cold import (
    STRATEGIES,
    attempt_order,
    reusable_attempts,
    summarize,
    verify_checkout,
)


def test_attempt_order_gives_each_strategy_every_position():
    questions = [{"index": 1}, {"index": 5}]
    order = list(attempt_order(questions, STRATEGIES, 3, 42))

    assert len(order) == 18
    for question in questions:
        for position in range(len(STRATEGIES)):
            by_question = [strategy for _, row, strategy in order if row == question]
            assert set(by_question[position::3]) == set(STRATEGIES)
    assert list(attempt_order(questions, STRATEGIES, 3, 42)) == order


def test_resume_keeps_benchmark_outcomes_and_retries_infrastructure_errors(tmp_path):
    question = {"index": 1, "question": "How does it run?", "answer": "It starts."}
    strategy = "targeted_memory_first"
    attempts = [(repeat, question, strategy) for repeat in range(1, 6)]
    checkpoint = tmp_path / "requests.jsonl"
    records = [
        {"repeat": 1, "answer_status": "answered"},
        {"repeat": 2, "error": "insufficient_quota"},
        {"repeat": 3, "answer_status": "generation_error"},
        {"repeat": 4, "answer_status": "insufficient_evidence"},
        {"repeat": 5, "answer_status": "invalid_citations"},
    ]
    checkpoint.write_bytes(
        b"".join(
            json.dumps(
                {
                    "strategy": strategy,
                    "question_index": 1,
                    "question": question["question"],
                    "reference_answer": question["answer"],
                    **record,
                }
            ).encode()
            + b"\n"
            for record in records
        )
        + b'{"answer":"\xe2'
    )
    saved = checkpoint.read_bytes()

    reused = reusable_attempts(checkpoint, attempts, {})
    assert set(reused) == {(repeat, strategy, 1) for repeat in (1, 4, 5)}
    assert checkpoint.read_bytes() == saved


def test_resume_rejects_different_settings_or_question_text(tmp_path):
    question = {"index": 0, "question": "How does it run?", "answer": "It starts."}
    strategy = "targeted_memory_first"
    checkpoint = tmp_path / "requests.jsonl"
    checkpoint.write_text(
        json.dumps(
            {
                "strategy": strategy,
                "question_index": 0,
                "repeat": 1,
                "answer_status": "answered",
                "question": "Another question",
                "reference_answer": question["answer"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    checkpoint.with_suffix(".run.json").write_text('{"seed": 0}', encoding="utf-8")
    attempts = [(1, question, strategy)]

    with pytest.raises(ValueError, match="Resume settings differ: seed"):
        reusable_attempts(checkpoint, attempts, {"seed": 1})
    with pytest.raises(ValueError, match="does not match"):
        reusable_attempts(checkpoint, attempts, {"seed": 0})


def test_checkout_verification_rejects_unpinned_or_modified_sources(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    git("init", "-q")
    (tmp_path / "code.py").write_text("x = 1\n", encoding="utf-8")
    git("add", "code.py")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        "one",
    )
    commit = git("rev-parse", "HEAD")
    config = RepositoryConfig(
        "example", "Example", tmp_path, tmp_path / "memory.json", commit
    )
    memory = ArchitectureMemory(repository_id="example", snapshot_id=commit)

    assert verify_checkout(config, memory) == commit
    with pytest.raises(ValueError, match="snapshot does not match"):
        verify_checkout(replace(config, commit="b" * 40), memory)
    with pytest.raises(ValueError, match="no Git checkout"):
        verify_checkout(replace(config, root=tmp_path / "absent"), memory)
    (tmp_path / "code.py").write_text("x = 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="local changes"):
        verify_checkout(config, memory)


def test_benchmark_summary_uses_only_paired_completed_attempts_for_break_even():
    def run(strategy, index, tokens):
        return {
            "strategy": strategy,
            "question_index": index,
            "route": "memory" if strategy == "memory_first" else "cold_search",
            "answer_status": "answered",
            "file_hit": True,
            "llm_calls": 1,
            "tool_calls": 0,
            "input_tokens": tokens,
            "output_tokens": 0,
            "elapsed_s": 1,
            "search_budget_exhausted": strategy == "cold_search",
        }

    records = [
        run("memory_first", 0, 30),
        run("cold_search", 0, 50),
        run("memory_first", 1, 800),
        {"strategy": "cold_search", "question_index": 1, "error": "unavailable"},
    ]
    summary = summarize(records, BuildCost(input_tokens=100, model="fake", elapsed_s=0))

    assert summary["break_even_questions"] == 5
    assert summary["break_even_matched_attempts"] == 1
    assert summary["cold_search"]["errors"] == 1
    assert summary["cold_search"]["search_budget_exhausted"] == 1


def test_targeted_comparison_pairs_same_question_and_repeat():
    def record(strategy, repeat, tokens, elapsed):
        return {
            "strategy": strategy,
            "question_index": 0,
            "repeat": repeat,
            "route": "memory",
            "answer_status": "answered",
            "file_hit": True,
            "llm_calls": 1,
            "tool_calls": 0,
            "input_tokens": tokens,
            "output_tokens": 0,
            "elapsed_s": elapsed,
        }

    records = [
        record("targeted_memory_first", 1, 20, 3),
        record("memory_first", 1, 35, 2),
        record("memory_first", 2, 999, 99),
        record("cold_search", 1, 100, 5),
    ]
    summary = summarize(
        records, None, ("memory_first", "cold_search", "targeted_memory_first")
    )
    assert summary["targeted_comparison"] == {
        "memory_first": {
            "matched_attempts": 1,
            "mean_token_difference": -15,
            "mean_latency_difference_s": 1,
        },
        "cold_search": {
            "matched_attempts": 1,
            "mean_token_difference": -80,
            "mean_latency_difference_s": -2,
        },
    }


def test_blind_grading_scores_human_checklists_and_abstention(tmp_path):
    results = tmp_path / "results.jsonl"
    record = {
        "question_index": 0,
        "question": "How are redirects handled?",
        "answer": "One correct fact.",
        "citations": [{"path": "sessions.py", "start_line": 1, "end_line": 4}],
        "answer_status": "answered",
        "route": "memory",
        "strategy": "memory_first",
    }
    results.write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                record,
                {
                    **record,
                    "answer_status": "insufficient_evidence",
                    "strategy": "memory_only",
                },
            ]
        ),
        encoding="utf-8",
    )
    rubric = {"0": ["Explains the first fact", "Explains the second fact"]}
    sheet, key = prepare(results, rubric, tmp_path / "grading", seed=0)
    (row,) = load_jsonl(sheet)
    assert {"strategy", "route"}.isdisjoint(row)
    with pytest.raises(ValueError, match="true or false"):
        summarize_grades(results, sheet, key)

    row["checklist"][0]["met"] = True
    row["checklist"][1]["met"] = False
    row["citations_support_answer"] = True
    sheet.write_text(json.dumps(row) + "\n", encoding="utf-8")
    summary = summarize_grades(results, sheet, key)["strategies"]

    assert summary["memory_first"]["checklist_accuracy"] == 0.5
    assert summary["memory_first"]["citation_support_rate_among_answers"] == 1
    assert summary["memory_only"]["checklist_accuracy"] == 0
    assert summary["memory_only"]["abstained_or_invalid"] == 1
