import subprocess
from pathlib import Path

import pytest

from app.models.memory import ArchitectureClaim, ArchitectureMemory, EvidencePointer
from app.services.repositories import content_hash
from app.services.staleness import StalenessError, compare_memory


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, check=True, text=True
    ).stdout.strip()


def commit(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(
        root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        message,
    )
    return git(root, "rev-parse", "HEAD")


def pointer(path: str, line: int, text: str | None) -> EvidencePointer:
    return EvidencePointer(
        path=path,
        start_line=line,
        end_line=line + len(text.split("\n")) - 1 if text is not None else line,
        content_hash=content_hash(text) if text is not None else None,
    )


def claim(name: str, *evidence: EvidencePointer) -> ArchitectureClaim:
    return ArchitectureClaim(
        claim_id=name, title=name, text=name, status="valid", evidence=list(evidence)
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    return tmp_path


def test_checks_moved_edited_deleted_and_renamed_evidence_at_commits(repo: Path):
    (repo / "a.py").write_text(
        "def keep():\n    return 1\n\ndef edit():\n    return 2\n"
    )
    (repo / "delete.py").write_text("DELETED = True\n")
    (repo / "rename.py").write_text("RENAMED = True\n")
    base = commit(repo, "base")
    keep = pointer("a.py", 1, "def keep():\n    return 1")
    edit = pointer("a.py", 4, "def edit():\n    return 2")
    memory = ArchitectureMemory(
        repository_id="local",
        snapshot_id=base,
        claims=[
            claim("move", keep),
            claim("edit", edit),
            claim("delete", pointer("delete.py", 1, "DELETED = True")),
            claim("rename", pointer("rename.py", 1, "RENAMED = True")),
            claim("mixed", keep, edit),
            claim("no-hash", pointer("a.py", 1, None)),
            claim("wrong-hash", pointer("a.py", 1, "not the original code")),
        ],
    )
    (repo / "a.py").write_text(
        "# prefix\n\ndef keep():\n    return 1\n\ndef edit():\n    return 3\n"
    )
    (repo / "delete.py").unlink()
    (repo / "rename.py").rename(repo / "with spaces.py")
    (repo / "added.py").write_text("ADDED = True\n")
    target = commit(repo, "target")
    git(repo, "tag", "v2")
    git(repo, "checkout", "--detach", "-q", base)
    (repo / "a.py").write_text("UNCOMMITTED = True\n")

    report = compare_memory(memory, repo, "v2")
    checks = {item.claim_id: item for item in report.claims}

    assert report.base_commit == base
    assert report.target_commit == target
    assert report.changed_paths == ["a.py", "added.py", "with spaces.py"]
    assert report.deleted_paths == ["delete.py", "rename.py"]
    assert report.renamed_paths == {"rename.py": "with spaces.py"}
    assert {name: check.status for name, check in checks.items()} == {
        "move": "valid",
        "edit": "stale",
        "delete": "stale",
        "rename": "valid",
        "mixed": "stale",
        "no-hash": "unknown",
        "wrong-hash": "unknown",
    }
    assert checks["move"].evidence == [pointer("a.py", 3, "def keep():\n    return 1")]
    assert checks["rename"].evidence == [pointer("with spaces.py", 1, "RENAMED = True")]
    assert checks["mixed"].evidence == checks["move"].evidence

    updated = report.apply(memory)
    assert updated.snapshot_id == target
    assert updated.claims[0].evidence[0].start_line == 3
    assert updated.claims[1].status == "stale"
    assert updated.claims[1].evidence == []
    assert memory.snapshot_id == base
    assert memory.claims[0].evidence[0].start_line == 1
    assert git(repo, "rev-parse", "HEAD") == base
    assert (repo / "a.py").read_text() == "UNCOMMITTED = True\n"


def test_matches_an_intact_block_moved_within_file(repo: Path):
    excerpt = "def find_me():\n    return 42"
    other_code = "\n".join(f"constant_{n} = {n}" for n in range(10))
    path = repo / "move.py"
    path.write_text(f"{excerpt}\n{other_code}\n")
    base = commit(repo, "base")
    path.write_text(f"{other_code}\n{excerpt}\n")
    target = commit(repo, "target")
    memory = ArchitectureMemory(
        repository_id="local",
        snapshot_id=base,
        claims=[claim("find", pointer("move.py", 1, excerpt))],
    )

    result = compare_memory(memory, repo, target).claims[0]

    assert result.status == "valid"
    assert result.evidence == [pointer("move.py", 11, excerpt)]


def test_repeated_text_without_context_is_unknown(repo: Path):
    path = repo / "repeated.py"
    path.write_text("value = 1\nvalue = 1\n")
    base = commit(repo, "base")
    path.write_text("value = 2\nvalue = 1\n")
    target = commit(repo, "target")
    memory = ArchitectureMemory(
        repository_id="local",
        snapshot_id=base,
        claims=[claim("first", pointer("repeated.py", 1, "value = 1"))],
    )

    result = compare_memory(memory, repo, target).claims[0]

    assert result.status == "unknown"
    assert result.evidence == []


def test_unavailable_commit_is_reported_without_changing_checkout(repo: Path):
    (repo / "source.py").write_text("value = 1\n")
    base = commit(repo, "base")
    memory = ArchitectureMemory(repository_id="local", snapshot_id=base)

    with pytest.raises(StalenessError, match="Cannot resolve Git commit 'missing'"):
        compare_memory(memory, repo, "missing")

    assert git(repo, "rev-parse", "HEAD") == base
