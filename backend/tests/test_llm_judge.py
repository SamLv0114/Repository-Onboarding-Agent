import json

import pytest

from app.services.repositories import REPO_ROOT
from evals.llm_judge import (
    JudgeError,
    agreement,
    cohen_kappa,
    filled_rows,
    judge_messages,
    parse_grade,
    run_judge,
    sample_rows,
)


def sheet_rows():
    return [
        {
            "grade_id": f"A000{n}",
            "question": "Where is authentication implemented?",
            "answer": "In require_user in src/auth.py.",
            "citations": [{"path": "src/auth.py", "start_line": 4, "end_line": 8}],
            "checklist": [
                {"criterion": "Names require_user.", "met": None},
                {"criterion": "Mentions PermissionError.", "met": None},
            ],
            "citations_support_answer": None,
        }
        for n in (1, 2, 3)
    ]


def reply(*met, supported=True):
    return json.dumps(
        {
            "criteria": [
                {"index": i, "reason": "r", "met": m} for i, m in enumerate(met, 1)
            ],
            "citations_support": {"reason": "r", "supported": supported},
        }
    )


class ScriptedJudge:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.messages = []

    def __call__(self, messages):
        self.messages.append(messages)
        return self.replies.pop(0), {"input_tokens": 100, "output_tokens": 10}


def test_judge_sees_cited_source_but_not_the_strategy():
    messages = judge_messages(sheet_rows()[0], REPO_ROOT)
    payload = json.loads(messages[1]["content"])

    assert "def require_user" in payload["cited_source"][0]["code"]
    assert payload["cited_source"][0]["code"].splitlines()[0].startswith("    4|")
    assert [c["index"] for c in payload["criteria"]] == [1, 2]
    assert "strategy" not in messages[1]["content"]


def test_parse_grade_rejects_wrong_shape():
    assert (
        parse_grade("```json\n" + reply(True, False) + "\n```", 2)["criteria"][1]["met"]
        is False
    )
    with pytest.raises(JudgeError):
        parse_grade(reply(True), 2)  # a criterion is missing
    with pytest.raises(JudgeError):
        parse_grade("not json", 2)
    with pytest.raises(JudgeError):
        parse_grade(reply(True, "yes"), 2)


def test_run_judge_retries_bad_replies_and_resumes_from_log(tmp_path):
    rows = sheet_rows()
    log = tmp_path / "log.jsonl"
    first = ScriptedJudge(
        "garbage", reply(True, False), reply(False, False, supported=False)
    )

    grades, failures = run_judge(rows[:2], REPO_ROOT, first, log, model="m", workers=1)

    assert failures == []
    assert len(first.messages) == 3  # one retry after the unreadable reply
    assert grades["A0001"]["usage"]["calls"] == 2

    second = ScriptedJudge(reply(True, True))
    grades, failures = run_judge(rows, REPO_ROOT, second, log, model="m", workers=1)

    assert len(second.messages) == 1  # only the answer not in the log
    filled = filled_rows(rows, grades)
    assert [[c["met"] for c in r["checklist"]] for r in filled] == [
        [True, False],
        [False, False],
        [True, True],
    ]
    assert [r["citations_support_answer"] for r in filled] == [True, False, True]
    assert rows[0]["checklist"][0]["met"] is None


def test_a_different_model_does_not_reuse_the_log(tmp_path):
    log = tmp_path / "log.jsonl"
    run_judge(
        sheet_rows()[:1],
        REPO_ROOT,
        ScriptedJudge(reply(True, True)),
        log,
        model="a",
        workers=1,
    )
    judge = ScriptedJudge(reply(False, False))

    grades, _ = run_judge(sheet_rows()[:1], REPO_ROOT, judge, log, model="b", workers=1)

    assert len(judge.messages) == 1
    assert grades["A0001"]["criteria"][0]["met"] is False


def test_failures_are_reported_not_raised(tmp_path):
    grades, failures = run_judge(
        sheet_rows()[:1],
        REPO_ROOT,
        ScriptedJudge("x", "y", "z"),
        tmp_path / "log.jsonl",
        model="m",
        workers=1,
    )

    assert grades == {}
    assert failures and failures[0].startswith("A0001: JudgeError")


def test_agreement_and_kappa():
    rows = sheet_rows()[:2]
    human = filled_rows(
        rows,
        {
            "A0001": {
                "criteria": [{"met": True}, {"met": False}],
                "citations_support": {"supported": True},
            },
            "A0002": {
                "criteria": [{"met": True}, {"met": True}],
                "citations_support": {"supported": True},
            },
        },
    )
    judge = filled_rows(
        rows,
        {
            "A0001": {
                "criteria": [{"met": True}, {"met": True}],
                "citations_support": {"supported": True},
            },
            "A0002": {
                "criteria": [{"met": True}, {"met": True}],
                "citations_support": {"supported": False},
            },
        },
    )

    report = agreement(human, judge)

    assert report["criteria_agreement"] == 0.75
    assert report["citation_support_agreement"] == 0.5
    assert report["mean_score_gap_judge_minus_human"] == 0.25
    assert {d["grade_id"] for d in report["disagreements"]} == {"A0001", "A0002"}
    assert cohen_kappa([(True, True), (False, False)]) == 1.0
    assert cohen_kappa([(True, False), (False, True)]) == -1.0


def test_sample_is_seeded_and_sorted():
    rows = [
        dict(row, grade_id=f"A{n:04d}") for n, row in enumerate(sheet_rows() * 4, 1)
    ]

    first = sample_rows(rows, 5, seed=0)

    assert first == sample_rows(rows, 5, seed=0)
    assert [r["grade_id"] for r in first] == sorted(r["grade_id"] for r in first)
    with pytest.raises(ValueError):
        sample_rows(rows, 99, seed=0)
