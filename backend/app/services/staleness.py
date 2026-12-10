"""Check memory evidence against two Git commits without changing the checkout."""

import subprocess
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field

from app.models.dependencies import DependencyReview
from app.models.memory import ArchitectureMemory, EvidencePointer
from app.services.dependency_review import exact_pins, review_dependencies
from app.services.repositories import content_hash

Status = Literal["valid", "stale", "unknown"]


class StalenessError(ValueError):
    """The requested Git comparison could not be performed."""


class EvidenceCheck(BaseModel):
    original: EvidencePointer
    mapped: EvidencePointer | None = None
    status: Status
    reason: str


class ClaimCheck(BaseModel):
    claim_id: str
    status: Status
    reasons: list[str]
    evidence: list[EvidencePointer]
    evidence_checks: list[EvidenceCheck]
    dependency_review: list[str] = Field(default_factory=list)


class StalenessReport(BaseModel):
    repository_id: str
    source_snapshot_id: str
    base_commit: str
    target_commit: str
    changed_paths: list[str]
    deleted_paths: list[str]
    renamed_paths: dict[str, str]
    claims: list[ClaimCheck]
    dependency_changes: list[DependencyReview] = Field(default_factory=list)
    dependency_reviews: list[DependencyReview] = Field(default_factory=list)

    def apply(self, memory: ArchitectureMemory) -> ArchitectureMemory:
        """Copy the memory to the target; only verified pointers refer to it."""
        if (
            memory.repository_id != self.repository_id
            or memory.snapshot_id != self.source_snapshot_id
            or [claim.claim_id for claim in memory.claims]
            != [check.claim_id for check in self.claims]
        ):
            raise ValueError("Staleness report belongs to a different memory")
        claims = [
            claim.model_copy(
                deep=True,
                update={
                    "status": check.status,
                    "evidence": [pointer.model_copy() for pointer in check.evidence],
                },
            )
            for claim, check in zip(memory.claims, self.claims, strict=True)
        ]
        return memory.model_copy(
            deep=True,
            update={
                "snapshot_id": self.target_commit,
                "claims": claims,
                "dependency_reviews": self.dependency_reviews,
            },
        )


@dataclass(frozen=True)
class FileChanges:
    changed_paths: list[str]
    deleted_paths: list[str]
    renamed_paths: dict[str, str]


def _git(root: Path, *args: str) -> bytes:
    try:
        return subprocess.run(
            ["git", "-C", str(root), "--literal-pathspecs", *args],
            capture_output=True,
            check=True,
        ).stdout
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode("utf-8", errors="replace").strip()
        raise StalenessError(detail or f"git {args[0]} failed") from error
    except OSError as error:
        raise StalenessError(str(error)) from error


def _commit(root: Path, ref: str) -> str:
    try:
        return (
            _git(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
            .decode("ascii")
            .strip()
        )
    except StalenessError as error:
        raise StalenessError(f"Cannot resolve Git commit {ref!r}") from error


def _file_changes(root: Path, base: str, target: str) -> FileChanges:
    raw = _git(
        root,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--find-renames",
        "--name-status",
        "-z",
        base,
        target,
        "--",
    )
    try:
        # NUL separators preserve filenames containing spaces, tabs or newlines.
        fields = iter(raw.decode("utf-8").split("\0")[:-1])
    except UnicodeDecodeError as error:
        raise StalenessError("Git diff contains a path that is not UTF-8") from error

    changed: set[str] = set()
    deleted: set[str] = set()
    renamed: dict[str, str] = {}
    for status in fields:
        path = next(fields)
        if status.startswith("R"):
            destination = next(fields)
            renamed[path] = destination
            deleted.add(path)
            changed.add(destination)
        elif status.startswith("C"):
            changed.add(next(fields))
        elif status == "D":
            deleted.add(path)
        else:
            changed.add(path)
    return FileChanges(sorted(changed), sorted(deleted), renamed)


def committed_file_lines(root: Path, commit: str, relative: str) -> list[str] | None:
    """Read only a regular file at the exact path in the specified Git tree."""
    record = _git(root, "ls-tree", "-z", commit, "--", relative).split(b"\0", 1)[0]
    if not record:
        return None
    metadata, path = record.split(b"\t", 1)
    mode, entry_type, oid = metadata.split()
    if (
        not mode.startswith(b"100")
        or entry_type != b"blob"
        or path != relative.encode("utf-8")
    ):
        return None
    return (
        _git(root, "cat-file", "blob", oid.decode("ascii")).decode("utf-8").splitlines()
    )


def _positions(lines: list[str], excerpt: list[str]) -> list[int]:
    """Find up to two exact occurrences, enough to determine uniqueness."""
    matches = []
    start = 0
    stop = len(lines) - len(excerpt) + 1
    while start < stop:
        try:
            index = lines.index(excerpt[0], start, stop)
        except ValueError:
            break
        if lines[index : index + len(excerpt)] == excerpt:
            matches.append(index)
            if len(matches) == 2:
                break
        start = index + 1
    return matches


def compare_memory(
    memory: ArchitectureMemory, root: Path, target_ref: str
) -> StalenessReport:
    """Compare evidence anchored at ``memory.snapshot_id`` to ``target_ref``."""
    top_level = _git(root, "rev-parse", "--show-toplevel").decode("utf-8").strip()
    if Path(top_level).resolve() != root.resolve():
        raise StalenessError(f"Not the root of a Git checkout: {root}")
    base = _commit(root, memory.snapshot_id)
    target = _commit(root, target_ref)
    changes = _file_changes(root, base, target)

    @cache
    def file_lines(commit: str, path: str) -> list[str] | None:
        return committed_file_lines(root, commit, path)

    @cache
    def matching_blocks(old_path: str, new_path: str):
        return SequenceMatcher(
            None,
            file_lines(base, old_path),
            file_lines(target, new_path),
            autojunk=False,
        ).get_matching_blocks()

    def check_evidence(pointer: EvidencePointer) -> EvidenceCheck:
        def result(
            status: Status, reason: str, mapped: EvidencePointer | None = None
        ) -> EvidenceCheck:
            return EvidenceCheck(
                original=pointer.model_copy(),
                mapped=mapped,
                status=status,
                reason=reason,
            )

        old_path = pointer.path
        path = PurePosixPath(old_path)
        if path.is_absolute() or ".." in path.parts or "\0" in old_path:
            return result("unknown", "invalid repository-relative evidence path")
        if pointer.content_hash is None:
            return result("unknown", "stored evidence has no content hash")
        old_start, old_end = pointer.start_line - 1, pointer.end_line
        try:
            old_lines = file_lines(base, old_path)
        except UnicodeDecodeError:
            return result("unknown", "base evidence file is not UTF-8 text")
        if old_lines is None or old_end > len(old_lines):
            return result("unknown", "evidence span is missing in the base commit")
        excerpt = old_lines[old_start:old_end]
        if content_hash("\n".join(excerpt)) != pointer.content_hash:
            return result(
                "unknown", "stored content hash does not match the base commit"
            )

        new_path = changes.renamed_paths.get(old_path, old_path)
        try:
            new_lines = file_lines(target, new_path)
        except UnicodeDecodeError:
            return result("stale", "evidence file became non-UTF-8")
        if new_lines is None:
            return result(
                "stale", "evidence file was deleted or is no longer a regular file"
            )

        if old_lines == new_lines:
            new_start = old_start
        else:
            matches = _positions(new_lines, excerpt)
            if not matches:
                return result("stale", "cited text changed or was removed")
            if len(matches) == 1 and len(_positions(old_lines, excerpt)) == 1:
                new_start = matches[0]
            else:
                # A diff can pick either copy of repeated text. Require the
                # corresponding unchanged block to contain unique context.
                new_start = None
                for old_index, new_index, length in matching_blocks(old_path, new_path):
                    if old_index <= old_start and old_end <= old_index + length:
                        context = old_lines[old_index : old_index + length]
                        if (
                            len(context) > len(excerpt)
                            and len(_positions(old_lines, context)) == 1
                            and len(_positions(new_lines, context)) == 1
                        ):
                            new_start = new_index + old_start - old_index
                        break
                if new_start is None:
                    return result(
                        "unknown", "cited text has more than one possible location"
                    )

        new_end = new_start + len(excerpt)
        if (
            content_hash("\n".join(new_lines[new_start:new_end]))
            != pointer.content_hash
        ):
            return result("stale", "content hash differs at the mapped location")
        mapped = pointer.model_copy(
            update={"path": new_path, "start_line": new_start + 1, "end_line": new_end}
        )
        reason = (
            "cited text is unchanged"
            if mapped == pointer
            else "cited text moved intact"
        )
        return result("valid", reason, mapped)

    def read_pins(commit: str) -> dict[str, str]:
        try:
            return exact_pins(file_lines(commit, "requirements.txt") or [])
        except UnicodeDecodeError:
            return {}

    old_pins, new_pins = read_pins(base), read_pins(target)
    new_reviews: list[DependencyReview] = []
    reviews = list(memory.dependency_reviews)
    if base != target and (old_pins != new_pins or reviews):
        paths = {
            path
            for path in _git(root, "ls-tree", "-r", "--name-only", "-z", target)
            .decode("utf-8", errors="surrogateescape")
            .split("\0")
            if path.endswith(".py")
            and not any(part.startswith(".") for part in path.split("/"))
        }
        new_reviews, reviews = review_dependencies(
            old_pins,
            new_pins,
            paths,
            lambda path: file_lines(target, path) or [],
            reviews,
        )

    checks = []
    for claim in memory.claims:
        evidence_checks = [check_evidence(pointer) for pointer in claim.evidence]
        statuses = {check.status for check in evidence_checks}
        reasons = [
            f"{check.original.path}:{check.original.start_line}-{check.original.end_line}: "
            f"{check.reason}"
            for check in evidence_checks
        ]
        status: Status = "valid"
        if "stale" in statuses or claim.status == "stale":
            status = "stale"
        elif "unknown" in statuses or not evidence_checks or claim.status == "unknown":
            status = "unknown"
        if not evidence_checks:
            reasons.append("claim has no stored evidence")
        if claim.status != "valid":
            reasons.append(f"claim was already {claim.status} in the base memory")
        checks.append(
            ClaimCheck(
                claim_id=claim.claim_id,
                status=status,
                reasons=reasons,
                evidence=[
                    check.mapped
                    for check in evidence_checks
                    if check.mapped is not None
                ],
                evidence_checks=evidence_checks,
                dependency_review=[
                    review.package
                    for review in reviews
                    if any(
                        check.mapped and check.mapped.path in review.affected_paths
                        for check in evidence_checks
                    )
                ],
            )
        )

    return StalenessReport(
        repository_id=memory.repository_id,
        source_snapshot_id=memory.snapshot_id,
        base_commit=base,
        target_commit=target,
        changed_paths=changes.changed_paths,
        deleted_paths=changes.deleted_paths,
        renamed_paths=changes.renamed_paths,
        claims=checks,
        dependency_changes=new_reviews,
        dependency_reviews=reviews,
    )
