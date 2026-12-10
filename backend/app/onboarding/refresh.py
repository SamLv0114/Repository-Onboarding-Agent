"""Rebuild only affected files in a clean checkout of the target snapshot."""

import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from app.models.memory import ArchitectureMemory
from app.onboarding.call_graph import CallGraph, build_call_graph
from app.onboarding.explore import MAX_README_CHARS, README_NAMES, explore, git_output
from app.onboarding.generate import build_memory
from app.services.staleness import StalenessError, StalenessReport, compare_memory


@dataclass(frozen=True)
class RefreshResult:
    memory: ArchitectureMemory
    report: StalenessReport
    rebuilt_files: tuple[str, ...]
    caller_files: tuple[str, ...]


def committed_source(
    root: Path, commit: str, path: str, *, errors: str = "strict"
) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), "show", f"{commit}:{path}"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise OSError(f"No source at {commit}:{path}")
    return result.stdout.decode("utf-8", errors=errors)


def tracked_source_paths(root: Path, commit: str) -> set[str]:
    result = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "-r", "-z", commit],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise StalenessError("Could not list tracked source files")
    paths = set()
    for entry in result.stdout.split(b"\0"):
        metadata, _, path = entry.partition(b"\t")
        if metadata.startswith((b"100644 blob ", b"100755 blob ")):
            paths.add(path.decode("utf-8", errors="surrogateescape"))
    return paths


def caller_files(
    root: Path,
    report: StalenessReport,
    target_graph: CallGraph,
    files: tuple[str, ...],
) -> set[str]:
    """Find direct callers of functions whose source changed between snapshots."""
    changed = set(report.changed_paths) | set(report.deleted_paths)
    if not any(path.endswith(".py") for path in changed):
        return set()

    def read_base(path: str) -> str:
        return committed_source(root, report.base_commit, path)

    base_graph = build_call_graph(
        root, set(files) | set(report.deleted_paths), read_source=read_base
    )

    def definitions(graph: CallGraph, commit: str) -> dict[str, tuple[str, list[str]]]:
        contents: dict[str, list[str]] = {}
        result = {}
        for function in graph.definitions:
            if function.path not in changed:
                continue
            if function.path not in contents:
                contents[function.path] = committed_source(
                    root, commit, function.path
                ).splitlines()
            lines = contents[function.path]
            result[function.qualified_name] = (
                function.path,
                lines[function.start_line - 1 : function.end_line],
            )
        return result

    before = definitions(base_graph, report.base_commit)
    after = definitions(target_graph, report.target_commit)
    changed_functions = {
        name
        for name in before.keys() | after.keys()
        if before.get(name) != after.get(name)
    }
    callers_of_changed_functions = {
        edge.path
        for edge in (*base_graph.edges, *target_graph.edges)
        if edge.callee in changed_functions
    }
    before_edges = {(edge.caller, edge.callee, edge.path) for edge in base_graph.edges}
    after_edges = {(edge.caller, edge.callee, edge.path) for edge in target_graph.edges}
    callers_with_changed_edges = {path for _, _, path in before_edges ^ after_edges}
    return (
        (callers_of_changed_functions | callers_with_changed_edges) & set(files)
    ) - changed


def refresh_memory(
    previous: ArchitectureMemory,
    root: Path,
    *,
    exclude: tuple[str, ...] = (),
    **build_options,
) -> RefreshResult:
    snapshot = explore(root, exclude)
    if snapshot.commit is None or git_output(root, "status", "--porcelain") != "":
        raise StalenessError(
            "Refresh requires a clean Git checkout at the target commit"
        )

    tracked_paths = tracked_source_paths(root, snapshot.commit)
    files = tuple(path for path in snapshot.files if path in tracked_paths)
    readme = next((name for name in README_NAMES if name in tracked_paths), None)
    snapshot = replace(
        snapshot,
        files=files,
        readme=(
            committed_source(root, snapshot.commit, readme, errors="replace")[
                :MAX_README_CHARS
            ]
            if readme
            else None
        ),
    )
    report = compare_memory(previous, root, snapshot.commit)
    if report.base_commit == report.target_commit:
        return RefreshResult(previous, report, (), ())

    checked = report.apply(previous)
    graph = build_call_graph(root, files)
    callers = caller_files(root, report, graph, files)
    rebuild = set(report.changed_paths) | callers
    for old, current in zip(previous.claims, checked.claims, strict=True):
        if current.level == "file" and current.status != "valid":
            rebuild.update(
                pointer.path for pointer in (*old.evidence, *current.evidence)
            )
    eligible_files = set(files)
    rebuild.intersection_update(eligible_files)

    retained = [
        claim
        for claim in checked.claims
        if claim.level == "file"
        and claim.status == "valid"
        and claim.evidence
        and all(
            pointer.path in eligible_files and pointer.path not in rebuild
            for pointer in claim.evidence
        )
    ]
    memory = build_memory(
        previous.repository_id,
        root,
        snapshot=snapshot,
        graph=graph,
        files_to_rebuild=rebuild,
        retained_claims=retained,
        **build_options,
    )
    memory = memory.model_copy(update={"dependency_reviews": report.dependency_reviews})
    return RefreshResult(memory, report, tuple(sorted(rebuild)), tuple(sorted(callers)))
