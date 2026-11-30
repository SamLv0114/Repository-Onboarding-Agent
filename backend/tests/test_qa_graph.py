import json
import shutil
from dataclasses import replace

import pytest
from fastapi import HTTPException

from app.agents import qa_graph
from app.agents.cold_search import SearchResult, keyword_search
from app.agents.qa_graph import answer_question, build_qa_graph
from app.models.answer import AnswerDraft
from app.models.memory import ArchitectureMemory, EvidencePointer
from app.models.qa import QARequest
from app.services import repositories


class FakeAnswerGenerator:
    """Answers (or declines) in order; repeats the last decision when exhausted."""

    def __init__(self, *can_answer: bool):
        self.calls = 0
        self.decisions = list(can_answer) or [True]

    def invoke(self, messages):
        can_answer = self.decisions[min(self.calls, len(self.decisions) - 1)]
        self.calls += 1

        return AnswerDraft(
            can_answer=can_answer,
            answer=("Authentication uses require_user." if can_answer else ""),
            evidence_ids=([1] if can_answer else []),
        )


class CountingSearcher:
    def __init__(self):
        self.calls = 0

    def __call__(self, question, root):
        self.calls += 1
        return keyword_search(question, root)


def run(question, strategy, generator, searcher=None):
    graph = build_qa_graph(
        answer_generator=generator,
        searcher=searcher or CountingSearcher(),
    )
    return graph.invoke(
        {
            "question": question,
            "repository_id": "demo-repo",
            "strategy": strategy,
        }
    )


def test_memory_hit_costs_one_llm_call():
    generator = FakeAnswerGenerator(True)
    searcher = CountingSearcher()

    result = run(
        "Where is authentication implemented?", "memory_first", generator, searcher
    )

    assert result["route"] == "memory"
    assert result["answer_status"] == "answered"
    assert result["answer_citations"][0].path == "src/auth.py"
    assert result["claims"][0].claim_id == "auth-001"
    assert generator.calls == 1
    assert searcher.calls == 0


def test_memory_miss_falls_back_to_search():
    # Memory has an auth claim, but it doesn't cover token rotation.
    generator = FakeAnswerGenerator(False, True)
    searcher = CountingSearcher()

    result = run(
        "How does authentication refresh token rotation work?",
        "memory_first",
        generator,
        searcher,
    )

    assert result["route"] == "live_search"
    assert result["answer_status"] == "answered"
    assert generator.calls == 2
    assert searcher.calls == 1


@pytest.mark.parametrize(
    ("strategy", "route", "search_calls"),
    [("memory_first", "live_search", 1), ("memory_only", "no_evidence", 0)],
)
def test_changed_evidence_excludes_old_claim_from_answer_model(
    tmp_path, monkeypatch, strategy, route, search_calls
):
    source = tmp_path / "source"
    shutil.copytree(repositories.REPO_ROOT, source)
    fixture = repositories.get_memory("demo-repo")
    auth = next(claim for claim in fixture.claims if claim.claim_id == "auth-001")
    pointer = EvidencePointer(path="src/auth.py", start_line=6, end_line=6)
    snippet = repositories.get_citation_excerpt(pointer, source)
    assert snippet is not None
    auth.evidence.append(
        pointer.model_copy(update={"content_hash": repositories.content_hash(snippet)})
    )
    path = source / pointer.path
    path.write_text(path.read_text().replace("demo-token", "rotated-token"))
    memory = ArchitectureMemory(
        repository_id="demo-repo", snapshot_id=fixture.snapshot_id, claims=[auth]
    )
    memory_file = tmp_path / "memory.json"
    repositories.write_memory(memory_file, memory)
    monkeypatch.setattr(
        repositories,
        "DEMO_REPOSITORY",
        replace(repositories.DEMO_REPOSITORY, root=source, memory_file=memory_file),
    )

    model = FakeAnswerGenerator(True)
    searcher = CountingSearcher()
    result = run("Where is authentication implemented?", strategy, model, searcher)

    assert result["claims"] == []
    assert result["route"] == route
    assert searcher.calls == model.calls == search_calls


def test_cold_search_skips_memory():
    generator = FakeAnswerGenerator(True)
    searcher = CountingSearcher()

    result = run(
        "Where is authentication implemented?", "cold_search", generator, searcher
    )

    assert result["route"] == "cold_search"
    assert result["claims"] == []
    assert generator.calls == 1
    assert searcher.calls == 1


def test_no_matching_memory_goes_straight_to_search():
    generator = FakeAnswerGenerator(True)

    result = run("Which payment webhook retries failures?", "memory_first", generator)

    assert result["route"] == "no_evidence"
    assert result["answer_status"] == "insufficient_evidence"
    # No memory and no search evidence: nothing to send to the LLM.
    assert generator.calls == 0


@pytest.mark.parametrize(
    ("question", "can_answer", "expected_route", "expected_status", "model_calls"),
    [
        ("Where is authentication implemented?", True, "memory", "answered", 1),
        (
            "How does authentication refresh token rotation work?",
            False,
            "no_evidence",
            "insufficient_evidence",
            1,
        ),
        (
            "Which payment webhook retries failures?",
            True,
            "no_evidence",
            "insufficient_evidence",
            0,
        ),
    ],
)
def test_memory_only_never_searches(
    question, can_answer, expected_route, expected_status, model_calls
):
    generator = FakeAnswerGenerator(can_answer)
    searcher = CountingSearcher()

    result = run(question, "memory_only", generator, searcher)

    assert result["route"] == expected_route
    assert result["answer_status"] == expected_status
    assert searcher.calls == 0
    assert generator.calls == model_calls


@pytest.mark.parametrize("strategy", ["cold_search", "memory_first"])
def test_search_budget_applies_to_baseline_and_fallback(monkeypatch, strategy):
    calls = []

    def fake_cold_search(question, root, *, max_steps):
        calls.append(max_steps)
        return SearchResult(
            citations=keyword_search(question, root).citations,
            tool_calls=2,
            steps=max_steps,
            budget_exhausted=True,
        )

    monkeypatch.setattr(qa_graph, "cold_search", fake_cold_search)
    request = QARequest(
        repository_id="demo-repo",
        question="Where is authentication implemented?",
        strategy=strategy,
        max_search_steps=4,
    )
    graph = build_qa_graph(
        answer_generator=FakeAnswerGenerator(strategy == "cold_search", True),
        max_search_steps=request.max_search_steps,
    )

    response = answer_question(request, graph=graph)

    assert calls == [4]
    assert response.answer_status == "answered"
    assert response.usage.search_steps == 4
    assert response.usage.search_budget_exhausted


def test_graph_abstains_when_evidence_insufficient():
    generator = FakeAnswerGenerator(False)

    result = run(
        "How does authentication refresh token rotation work?",
        "memory_first",
        generator,
    )

    assert result["route"] in {"live_search", "no_evidence"}
    assert result["answer_status"] == "insufficient_evidence"
    assert result["answer_citations"] == []


def test_answer_question_reports_route_and_usage():
    graph = build_qa_graph(
        answer_generator=FakeAnswerGenerator(True), searcher=CountingSearcher()
    )

    response = answer_question(
        QARequest(
            repository_id="demo-repo",
            question="Where is authentication implemented?",
            strategy="memory_first",
        ),
        graph=graph,
    )

    assert response.strategy_used == "memory"
    assert response.answer_status == "answered"
    assert response.matched_claim_ids == ["auth-001"]
    assert response.is_demo is False
    assert response.usage is not None
    assert response.usage.tool_calls == 0


def test_answer_question_rejects_unknown_repository():
    with pytest.raises(HTTPException) as error:
        answer_question(
            QARequest(repository_id="not-a-repo", question="Where is auth?"),
            graph=build_qa_graph(answer_generator=FakeAnswerGenerator()),
        )

    assert error.value.status_code == 404


def test_memory_first_without_memory_searches_code(tmp_path, monkeypatch):
    monkeypatch.setattr(
        repositories,
        "DEMO_REPOSITORY",
        replace(repositories.DEMO_REPOSITORY, memory_file=tmp_path / "none.json"),
    )
    generator = FakeAnswerGenerator(True)
    searcher = CountingSearcher()
    graph = build_qa_graph(answer_generator=generator, searcher=searcher)

    response = answer_question(
        QARequest(
            repository_id="demo-repo",
            question="Where is authentication implemented?",
            strategy="memory_first",
        ),
        graph=graph,
    )

    assert response.strategy_used == "live_search"
    assert response.answer_status == "answered"
    assert response.note is not None and "no architecture memory" in response.note
    assert searcher.calls == 1
    # Nothing to answer from memory, so the only LLM call is after the search.
    assert generator.calls == 1


def test_note_is_empty_when_memory_exists():
    graph = build_qa_graph(
        answer_generator=FakeAnswerGenerator(True), searcher=CountingSearcher()
    )

    response = answer_question(
        QARequest(
            repository_id="demo-repo",
            question="Where is authentication implemented?",
        ),
        graph=graph,
    )

    assert response.note is None


def test_memory_answer_can_omit_claim_summaries():
    class Recording(FakeAnswerGenerator):
        def __init__(self):
            super().__init__(True)
            self.payloads = []

        def invoke(self, messages):
            self.payloads.append(json.loads(messages[-1][1]))
            return super().invoke(messages)

    state = {
        "question": "Where is authentication implemented?",
        "repository_id": "demo-repo",
        "strategy": "memory_first",
    }
    with_claims, without_claims = Recording(), Recording()
    build_qa_graph(with_claims, CountingSearcher()).invoke(state)
    result = build_qa_graph(
        without_claims, CountingSearcher(), claim_summaries=False
    ).invoke(state)

    assert "memory_claims" in with_claims.payloads[0]
    assert "memory_claims" not in without_claims.payloads[0]
    assert without_claims.payloads[0]["evidence"] == with_claims.payloads[0]["evidence"]
    assert result["route"] == "memory"


def test_broad_questions_fall_back_to_repository_claims():
    from app.models.memory import ArchitectureClaim
    from app.services.retrieval import top_memory_claims

    pointer = EvidencePointer(path="src/auth.py", start_line=4, end_line=8)
    memory = ArchitectureMemory(
        repository_id="demo-repo",
        snapshot_id="x",
        claims=[
            ArchitectureClaim(
                claim_id="file-001",
                title="Token check",
                text="Checks tokens.",
                keywords=["token"],
                level="file",
                status="valid",
                evidence=[pointer],
            ),
            ArchitectureClaim(
                claim_id="repository-001",
                title="Overview",
                text="A web app.",
                level="repository",
                status="valid",
                evidence=[pointer],
            ),
        ],
    )

    overview = top_memory_claims("What does this repository do?", memory)
    specific = top_memory_claims("How is the token checked?", memory)

    assert [c.claim_id for c in overview] == ["repository-001"]
    assert [c.claim_id for c in specific] == ["file-001"]
