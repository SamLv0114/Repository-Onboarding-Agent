import json

import pytest

from app.agents.cold_search import RepositoryTools, SearchResult
from app.agents.qa_graph import build_qa_graph
from app.models.answer import DependencyAnswerDraft, DependencyStatement
from app.models.qa import Citation
from app.services.answering import verified_dependency_answer
from app.services.coverage import (
    CoverageDraft,
    CoveragePartDraft,
    CoverageReview,
    ReviewedPart,
)
from app.services.dependency_review import exact_pins
from app.services.repositories import RepositoryConfig, write_memory
from app.services.staleness import compare_memory
from scripts.demo_dependency_refresh import (
    LOCAL_PART,
    MISSING_PART,
    commit,
    fixture,
    run_demo,
)


@pytest.mark.parametrize("has_evidence", [True, False])
def test_pin_only_refresh_and_targeted_answer(tmp_path, has_evidence):
    result = run_demo(tmp_path, include_new_evidence=has_evidence)
    assert result["changed_files"] == ["requirements.txt"]
    (change,) = result["dependency_changes"]
    assert (
        change["package"],
        change["previous_version"],
        change["current_version"],
    ) == (
        "rate-rules",
        "1.0",
        "2.0",
    )
    assert change["affected_paths"] == ["shipping.py"]
    assert result["claims"] == [
        {
            "id": "shipping.py",
            "source_status": "valid",
            "dependency_review": ["rate-rules"],
        },
        {"id": "formatting.py", "source_status": "valid", "dependency_review": []},
    ]
    assert result["route"] == "targeted_search"
    (query,) = result["search_requests"]
    assert MISSING_PART in query
    assert LOCAL_PART not in query
    assert "shipping.py" in result["citations"]
    assert "dependency-evidence/rate-rules/1.0.md" not in result["citations"]
    if has_evidence:
        assert "dependency-evidence/rate-rules/2.0.md" in result["citations"]
        assert "dollars" in result["answer"]
    else:
        assert "Could not verify" in result["answer"]
        assert "dollars" not in result["answer"]


def test_generic_search_cannot_use_historical_dependency_evidence(tmp_path):
    fixture(tmp_path, True)
    tools = RepositoryTools(tmp_path)
    assert "dependency-evidence" not in tools.list_dir(".")
    path = "dependency-evidence/rate-rules/1.0.md"
    assert tools.read_file(path, 1, 1).startswith("Error")
    assert tools.grep("cents") == "No matches."
    assert tools.evidence == []


def test_dependency_response_rejects_call_site_as_proof_of_library_behavior():
    source = Citation(
        path="shipping.py", start_line=1, end_line=1, preview="rate_rules.fee(5)"
    )
    answer = verified_dependency_answer(
        DependencyAnswerDraft(
            repository_answer="Calls fee(5).",
            repository_evidence_ids=[1],
            dependency_answers=[
                DependencyStatement(
                    package="rate-rules", text="Unsupported.", evidence_ids=[1]
                )
            ],
            unverified_parts=[],
        ),
        [source],
        [
            {
                "package": "rate-rules",
                "version_evidence_path": "dependency-evidence/rate-rules/2.0.md",
            }
        ],
    )
    assert answer.citations == [source]
    assert "Unsupported" not in answer.answer
    assert "Could not verify" in answer.answer


def test_pin_reviews_persist_and_unrelated_text_change_does_not_create_new_review(
    tmp_path,
):
    original = fixture(tmp_path, True)
    (tmp_path / "requirements.txt").write_text("rate-rules==2.0\n", encoding="utf-8")
    first = compare_memory(original, tmp_path, commit(tmp_path, "New pin"))
    (tmp_path / "formatting.py").write_text("separator = '|'\n", encoding="utf-8")
    later = compare_memory(
        first.apply(original), tmp_path, commit(tmp_path, "Unrelated edit")
    )
    assert not later.dependency_changes
    assert [review.current_version for review in later.dependency_reviews] == ["2.0"]
    assert later.claims[0].dependency_review == ["rate-rules"]


def test_pins_ignore_ranges_and_ambiguous_versions():
    assert exact_pins(
        [
            "Rate_Rules == 2.0 # comment",
            "helper>=1.0",
            "other==2.*",
            "ambiguous==1.0",
            "ambiguous==2.0",
            "extra[feature]==1.0",
        ]
    ) == {"rate-rules": "2.0"}


@pytest.mark.parametrize("covered", [True, False])
def test_targeted_search_short_circuits_full_coverage_and_falls_back_without_evidence(
    tmp_path,
    covered,
):
    root = tmp_path / "repo"
    root.mkdir()
    memory = fixture(root, True)
    path = tmp_path / "memory.json"
    write_memory(path, memory)
    repository = RepositoryConfig("example", "Example", root, path, memory.snapshot_id)
    searches = []
    question = "Where does shipping call rate_rules?"

    class Coverage:
        def invoke(self, messages):
            payload = json.loads(messages[1][1])
            evidence_id = next(
                item["id"]
                for item in payload["evidence"]
                if item["path"] == "shipping.py"
            )
            ids = [evidence_id] if covered else []
            return CoverageDraft(
                parts=[CoveragePartDraft(question=question, evidence_ids=ids)],
                answer="shipping.py calls rate_rules." if covered else "",
                answer_evidence_ids=ids,
            )

    class Review:
        def invoke(self, messages):
            payload = json.loads(messages[1][1])
            return CoverageReview(
                parts=[
                    ReviewedPart(
                        part_id=1,
                        evidence_ids=[payload["evidence"][0]["id"]],
                        search_question="",
                    )
                ],
                additional_missing_parts=[],
            )

    def search(query, root):
        searches.append(query)
        return SearchResult([])

    state = build_qa_graph(
        coverage_generator=Coverage(),
        coverage_reviewer=Review(),
        searcher=search,
    ).invoke(
        {
            "question": question,
            "repository_id": "example",
            "repository": repository,
            "strategy": "targeted_memory_first",
        }
    )
    assert searches == ([] if covered else [question])
    assert state["route"] == ("memory" if covered else "no_evidence")


@pytest.mark.parametrize("initially_complete", [True, False])
def test_targeted_search_combines_distinct_sources_and_checks_original_question(
    tmp_path,
    initially_complete,
):
    from app.models.answer import AnswerDraft

    root = tmp_path / "repo"
    root.mkdir()
    memory = fixture(root, True)
    memory_file = tmp_path / "memory.json"
    write_memory(memory_file, memory)
    repository = RepositoryConfig(
        "example", "Example", root, memory_file, memory.snapshot_id
    )
    covered_part = "Which function computes shipping?"
    searched_part = "Which separator is defined in formatting.py?"
    question = f"{covered_part} {searched_part}"
    calls = []
    reviews = []

    class Coverage:
        def invoke(self, messages):
            payload = json.loads(messages[1][1])
            seed_id = next(
                item["id"]
                for item in payload["evidence"]
                if item["path"] == "shipping.py"
            )
            return CoverageDraft(
                parts=[
                    CoveragePartDraft(question=covered_part, evidence_ids=[seed_id]),
                    CoveragePartDraft(
                        question=searched_part,
                        evidence_ids=[seed_id] if initially_complete else [],
                    ),
                ],
                answer="A proposed complete answer." if initially_complete else "",
                answer_evidence_ids=[seed_id] if initially_complete else [],
            )

    class Review:
        def invoke(self, messages):
            payload = json.loads(messages[1][1])
            reviews.append(payload)
            return CoverageReview(
                parts=[
                    ReviewedPart(
                        part_id=1,
                        evidence_ids=[payload["evidence"][0]["id"]],
                        search_question="",
                    ),
                    ReviewedPart(
                        part_id=2, evidence_ids=[], search_question=searched_part
                    ),
                ],
                additional_missing_parts=[],
            )

    class Answer:
        def invoke(self, messages):
            payload = json.loads(messages[1][1])
            assert payload["question"] == question
            assert payload["parts_to_verify"] == [searched_part]
            assert [item["path"] for item in payload["evidence"]] == [
                "shipping.py",
                "formatting.py",
            ]
            return AnswerDraft(
                can_answer=True,
                answer="shipping(); comma separator.",
                evidence_ids=[1, 2],
            )

    def search(query, root):
        calls.append(query)
        tools = RepositoryTools(root)
        tools.read_file("formatting.py", 1, 1)
        tools.read_file("shipping.py", 1, 4)
        return SearchResult(tools.evidence, tool_calls=2, steps=1)

    state = build_qa_graph(
        coverage_generator=Coverage(),
        coverage_reviewer=Review(),
        searcher=search,
        answer_generator=Answer(),
    ).invoke(
        {
            "question": question,
            "repository_id": "example",
            "repository": repository,
            "strategy": "targeted_memory_first",
        }
    )
    assert len(reviews) == int(initially_complete)
    assert len(calls) == 1
    assert searched_part in calls[0]
    assert covered_part not in calls[0]
    assert state["answer_status"] == "answered"
    assert state["search_steps"] == 1
    assert [item.path for item in state["answer_citations"]] == [
        "shipping.py",
        "formatting.py",
    ]
