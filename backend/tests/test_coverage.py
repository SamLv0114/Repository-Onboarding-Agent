import json

import pytest

from app.models.qa import Citation
from app.services.coverage import (
    CoverageDraft,
    CoveragePartDraft,
    CoverageReview,
    ReviewedPart,
    assess_coverage,
)


class Stub:
    def __init__(self, reply):
        self.reply = reply
        self.payloads = []

    def invoke(self, messages):
        self.payloads.append(json.loads(messages[1][1]))
        return self.reply


def citation(path, preview):
    return Citation(path=path, start_line=1, end_line=1, preview=preview)


def draft(parts, answer_ids):
    return CoverageDraft(
        parts=[
            CoveragePartDraft(question=question, evidence_ids=ids)
            for question, ids in parts
        ],
        answer="A proposed answer." if answer_ids else "",
        answer_evidence_ids=answer_ids,
    )


def verdict(part_id, ids=(), search=""):
    return ReviewedPart(part_id=part_id, evidence_ids=list(ids), search_question=search)


def test_review_retains_direct_javascript_evidence_and_searches_for_a_call_site():
    question = "How is the payload parsed and when do parsed values get filtered?"
    parsed = citation(
        "src/parse.js", "export const parse = input => JSON.parse(input);"
    )
    decoy = citation(
        "src/filter.js", "export const visible = xs => xs.filter(x => x.ok);"
    )
    unselected = citation(
        "src/request.js", "export const run = raw => visible(parse(raw));"
    )
    search = "Which request entry point applies the payload filter, and when?"
    planner = Stub(draft([("How is the payload parsed?", [1]), ("When?", [2])], [1, 2]))
    reviewer = Stub(
        CoverageReview(
            parts=[verdict(1, [1]), verdict(2, search=search)],
            additional_missing_parts=[],
        )
    )

    assessment = assess_coverage(
        question, [parsed, decoy, unselected], generator=planner, reviewer=reviewer
    )

    assert assessment is not None and assessment.answer is None
    assert assessment.parts[0].citations == (parsed,)
    assert assessment.parts[1].citations == ()
    assert assessment.parts[1].question == search
    (reviewed,) = reviewer.payloads
    assert reviewed["question"] == question
    assert [item["id"] for item in reviewed["evidence"]] == [1, 2]


def test_review_can_recover_a_requirement_omitted_from_the_decomposition():
    question = (
        "What is the default timeout and what if the configured value is invalid?"
    )
    default = citation("settings.py", "DEFAULT_TIMEOUT = 10")
    planner = Stub(draft([("What is the default timeout?", [1])], [1]))
    omitted = "How does timeout parsing handle invalid values?"
    reviewer = Stub(
        CoverageReview(parts=[verdict(1, [1])], additional_missing_parts=[omitted])
    )

    assessment = assess_coverage(
        question, [default], generator=planner, reviewer=reviewer
    )

    assert assessment is not None and assessment.answer is None
    assert assessment.parts[0].citations == (default,)
    assert assessment.parts[1].question == omitted


def test_verified_default_can_be_answered_from_memory():
    question = "What is the default timeout?"
    default = citation("settings.py", "DEFAULT_TIMEOUT = 10")
    planner = Stub(draft([(question, [1])], [1]))
    reviewer = Stub(
        CoverageReview(parts=[verdict(1, [1])], additional_missing_parts=[])
    )

    assessment = assess_coverage(
        question, [default], generator=planner, reviewer=reviewer
    )

    assert assessment is not None and assessment.answer is not None
    assert assessment.answer.citations == [default]


@pytest.mark.parametrize("bad_id", [0, 2])
def test_reviewer_must_cite_only_the_proposed_answers_evidence(bad_id):
    question = "How do validation and persistence connect?"
    model_code = citation(
        "domain/model.py", "def validate(record): return bool(record)"
    )
    caller = citation("service/io.py", "if validate(record): store(record)")
    planner = Stub(draft([(question, [1, 2])], [1]))
    reviewer = Stub(
        CoverageReview(parts=[verdict(1, [bad_id])], additional_missing_parts=[])
    )

    assert (
        assess_coverage(
            question, [model_code, caller], generator=planner, reviewer=reviewer
        )
        is None
    )


def test_partial_coverage_already_routes_to_search_without_a_review():
    question = "Where is the CSS loaded, and what controls request retries?"
    style = citation("app.ts", 'import "./style.css";')
    planner = Stub(
        draft([("Where is the CSS loaded?", [1]), ("What controls retries?", [])], [])
    )
    reviewer = Stub(None)
    assessment = assess_coverage(
        question, [style], generator=planner, reviewer=reviewer
    )
    assert assessment is not None and assessment.answer is None
    assert not reviewer.payloads
