"""Exercise the real refresh and QA graph on two commits without model credentials."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from app.agents.cold_search import RepositoryTools, SearchResult
from app.agents.qa_graph import build_qa_graph
from app.models.answer import DependencyAnswerDraft, DependencyStatement
from app.models.memory import ArchitectureClaim, ArchitectureMemory, EvidencePointer
from app.models.onboarding import RepositoryClaimsDraft
from app.onboarding.refresh import refresh_memory
from app.services.coverage import CoverageDraft, CoveragePartDraft
from app.services.repositories import RepositoryConfig, content_hash, write_memory

LOCAL_PART = "What value does shipping pass to rate_rules?"
MISSING_PART = "How does the new rate_rules version interpret that value?"
QUESTION = f"{LOCAL_PART} {MISSING_PART}"


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=RepoLens demo",
            "-c",
            "user.email=demo@example.invalid",
            *args,
        ],
        text=True,
    ).strip()


def commit(root: Path, message: str) -> str:
    git(root, "add", ".")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


def fixture(root: Path, include_new_evidence: bool) -> ArchitectureMemory:
    git(root, "init", "-q")
    (root / "shipping.py").write_text(
        "import rate_rules\n\ndef shipping():\n    return rate_rules.fee(5)\n",
        encoding="utf-8",
    )
    (root / "formatting.py").write_text("separator = ','\n", encoding="utf-8")
    (root / "requirements.txt").write_text("rate-rules==1.0\n", encoding="utf-8")
    versions = root / "dependency-evidence" / "rate-rules"
    versions.mkdir(parents=True)
    (versions / "1.0.md").write_text(
        "fee(5) interprets 5 as cents.\n", encoding="utf-8"
    )
    if include_new_evidence:
        (versions / "2.0.md").write_text(
            "fee(5) interprets 5 as dollars.\n", encoding="utf-8"
        )
    base = commit(root, "Initial package pin")
    claims = []
    for path, title in [
        ("shipping.py", "Shipping calls rate_rules"),
        ("formatting.py", "Formatting sets a separator"),
    ]:
        source = (root / path).read_text(encoding="utf-8").splitlines()
        claims.append(
            ArchitectureClaim(
                claim_id=path,
                title=title,
                text=title,
                status="valid",
                evidence=[
                    EvidencePointer(
                        path=path,
                        start_line=1,
                        end_line=len(source),
                        content_hash=content_hash("\n".join(source)),
                    )
                ],
            )
        )
    return ArchitectureMemory(repository_id="example", snapshot_id=base, claims=claims)


class DemoSummary:
    def invoke(self, messages):
        return RepositoryClaimsDraft(claims=[])


class DemoCoverage:
    def invoke(self, messages):
        evidence = json.loads(messages[1][1])["evidence"]
        case = next(item for item in evidence if item["path"] == "shipping.py")
        return CoverageDraft(
            parts=[
                CoveragePartDraft(question=LOCAL_PART, evidence_ids=[case["id"]]),
                CoveragePartDraft(question=MISSING_PART, evidence_ids=[]),
            ],
            answer="",
            answer_evidence_ids=[],
        )


class DemoAnswer:
    def invoke(self, messages):
        payload = json.loads(messages[1][1])
        paths = {item["path"]: item for item in payload["evidence"]}
        pin_path = payload["dependency_reviews"][0]["version_evidence_path"]
        version_evidence = paths.get(pin_path)
        return DependencyAnswerDraft(
            repository_answer="shipping passes 5 to rate_rules.fee.",
            repository_evidence_ids=[paths["shipping.py"]["id"]],
            dependency_answers=[
                DependencyStatement(
                    package="rate-rules",
                    text=version_evidence["source"],
                    evidence_ids=[version_evidence["id"]],
                )
            ]
            if version_evidence
            else [],
            unverified_parts=[] if version_evidence else [MISSING_PART],
        )


def run_demo(workspace: Path, *, include_new_evidence: bool = True) -> dict:
    root = workspace / "source"
    root.mkdir()
    previous = fixture(root, include_new_evidence)
    (root / "requirements.txt").write_text("rate-rules==2.0\n", encoding="utf-8")
    target = commit(root, "Only the package pin changed")
    refreshed = refresh_memory(previous, root, repository_generator=DemoSummary())
    memory_file = workspace / "memory.json"
    write_memory(memory_file, refreshed.memory)
    repository = RepositoryConfig("example", "Shipping demo", root, memory_file, target)

    searches = []

    def search(question: str, source: Path) -> SearchResult:
        searches.append(question)
        tools = RepositoryTools(source)
        # Execute the real source tools. Version documents are selected by the backend.
        tools.read_file("shipping.py", 1, 4)
        return SearchResult(tools.evidence, tool_calls=1, steps=1)

    graph = build_qa_graph(
        coverage_generator=DemoCoverage(),
        answer_generator=DemoAnswer(),
        searcher=search,
    )
    state = graph.invoke(
        {
            "question": QUESTION,
            "repository_id": "example",
            "repository": repository,
            "strategy": "targeted_memory_first",
        }
    )
    return {
        "model": "deterministic offline fixture",
        "changed_files": refreshed.report.changed_paths,
        "dependency_changes": [
            review.model_dump() for review in refreshed.report.dependency_changes
        ],
        "claims": [
            {
                "id": claim.claim_id,
                "source_status": claim.status,
                "dependency_review": claim.dependency_review,
            }
            for claim in refreshed.report.claims
        ],
        "search_requests": searches,
        "route": state["route"],
        "answer": state["answer"],
        "citations": [citation.path for citation in state["answer_citations"]],
    }


def main() -> None:
    with TemporaryDirectory(prefix="repolens-dependencies-") as directory:
        workspace = Path(directory)
        for case in ("with-version-evidence", "without-version-evidence"):
            folder = workspace / case
            folder.mkdir()
            result = run_demo(
                folder, include_new_evidence=case == "with-version-evidence"
            )
            print(json.dumps({"case": case, **result}, indent=2))


if __name__ == "__main__":
    main()
