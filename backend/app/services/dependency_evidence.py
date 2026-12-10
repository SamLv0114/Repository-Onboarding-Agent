"""Repository-provided excerpts scoped to an exact reviewed dependency pin."""

import re
from pathlib import Path

from app.models.dependencies import DependencyReview
from app.models.memory import EvidencePointer
from app.models.qa import Citation
from app.services.repositories import (
    DEPENDENCY_EVIDENCE_DIRECTORY,
    get_citation_excerpt,
)
from app.services.staleness import StalenessError, committed_file_lines

MAX_DEPENDENCY_LINES = 40
MAX_DEPENDENCY_SOURCES = 3


def evidence_path(review: DependencyReview) -> str | None:
    if review.current_version is None:
        return None
    return (
        f"{DEPENDENCY_EVIDENCE_DIRECTORY}/{review.package}/{review.current_version}.md"
    )


def relevant_reviews(
    reviews: list[DependencyReview], question: str, citations: list[Citation]
) -> list[DependencyReview]:
    paths = {citation.path for citation in citations}
    names = set(re.findall(r"[a-z0-9_-]+", question.lower()))
    return [
        review
        for review in reviews
        if review.package in names
        or review.package.replace("-", "_") in names
        or paths.intersection(review.affected_paths)
    ]


def read_dependency_evidence(
    root: Path, snapshot_id: str, reviews: list[DependencyReview]
) -> list[Citation]:
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", snapshot_id):
        return []
    citations = []
    for review in reviews:
        path = evidence_path(review)
        if path is None:
            continue
        try:
            committed = committed_file_lines(root, snapshot_id, path)
        except (StalenessError, UnicodeError):
            continue
        if not committed:
            continue
        end_line = min(len(committed), MAX_DEPENDENCY_LINES)
        excerpt = "\n".join(committed[:end_line])
        if not excerpt.strip():
            continue
        pointer = EvidencePointer(path=path, start_line=1, end_line=end_line)
        if get_citation_excerpt(pointer, root) == excerpt:
            citations.append(
                Citation(path=path, start_line=1, end_line=end_line, preview=excerpt)
            )
        if len(citations) == MAX_DEPENDENCY_SOURCES:
            break
    return citations


def dependency_context(
    reviews: list[DependencyReview], citations: list[Citation]
) -> list[dict]:
    paths = {citation.path for citation in citations}
    context = []
    for review in reviews:
        path = evidence_path(review)
        context.append(
            {
                "package": review.package,
                "previous_pin": review.previous_version,
                "current_pin": review.current_version,
                "version_evidence_path": path if path in paths else None,
            }
        )
    return context
