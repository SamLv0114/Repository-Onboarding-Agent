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
