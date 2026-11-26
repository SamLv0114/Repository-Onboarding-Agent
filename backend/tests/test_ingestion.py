import json
import shutil
import subprocess
from threading import Event

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.onboarding import DraftClaim, DraftEvidence, FileClaimsDraft
from app.services import ingestion, repositories
from app.services.repositories import REPO_ROOT, added_entry, update_added_entry
from tests.test_onboarding import FakeFileGenerator, FakeRepositoryGenerator

client = TestClient(app)


@pytest.fixture(autouse=True)
def runtime_dir(tmp_path, monkeypatch):
    """Keep added repositories out of the real data/runtime directory."""
    monkeypatch.setattr(repositories, "RUNTIME_ROOT", tmp_path / "runtime")
    monkeypatch.setattr(ingestion, "_running", set())


@pytest.fixture
def source_repo(tmp_path):
    """A local git repository with the demo sources, standing in for GitHub."""
    source = tmp_path / "source"
    shutil.copytree(REPO_ROOT, source)
    for args in (
        ["init", "--quiet"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "x"],
    ):
        subprocess.run(["git", "-C", str(source), *args], check=True)
    return source


def register(repository_id="acme-widgets"):
    update_added_entry(
        repository_id,
        name="acme/widgets",
        url="https://github.com/acme/widgets.git",
        commit=None,
        status="queued",
    )
    return repository_id


def ingest(repository_id, source):
    ingestion.run_ingestion(
        repository_id,
        clone_url=str(source),
        workers=1,
        file_generator=FakeFileGenerator(),
        repository_generator=FakeRepositoryGenerator(),
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/psf/requests",
        "https://github.com/psf/requests.git",
        "https://github.com/psf/requests/",
        " https://github.com/pallets/flask ",
    ],
)
def test_accepts_github_repository_links(url):
    assert ingestion.parse_github_url(url)[0] in {"psf", "pallets"}


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/psf/requests",
        "https://gitlab.com/psf/requests",
        "https://github.com/psf",
        "https://github.com/psf/requests/tree/main",
        "https://github.com/psf/..",
        "file:///etc/passwd",
        "--upload-pack=touch /tmp/x",
    ],
)
def test_rejects_other_links(url):
    with pytest.raises(ValueError):
        ingestion.parse_github_url(url)


def test_add_repository_rejects_invalid_link():
    response = client.post("/api/repositories", json={"url": "https://example.com/x"})

    assert response.status_code == 422
    assert "github.com/owner/repo" in response.json()["detail"]


def test_add_repository_starts_background_onboarding(monkeypatch):
    started = []
    monkeypatch.setattr(ingestion, "run_in_background", started.append)

    response = client.post(
        "/api/repositories", json={"url": "https://github.com/Acme/Widgets"}
    )

    assert response.status_code == 202
    assert response.json()["repository_id"] == "acme-widgets"
    assert response.json()["status"] == "queued"
    assert started == ["acme-widgets"]
    # Adding the same link while it runs doesn't start a second job.
    client.post("/api/repositories", json={"url": "https://github.com/acme/widgets"})
    assert started == ["acme-widgets"]


def test_ingestion_clones_and_builds_memory(source_repo):
    repository_id = register()

    ingest(repository_id, source_repo)

    summary = client.get(f"/api/repositories/{repository_id}").json()
    assert summary["status"] == "ready", summary["error"]
    assert summary["memory_available"] is True
    assert summary["progress"] == {"done": 3, "total": 3}
    assert len(summary["snapshot_id"]) == 40

    memory = client.get(f"/api/repositories/{repository_id}/memory").json()
    assert memory["snapshot_id"] == summary["snapshot_id"]
    assert [c["claim_id"] for c in memory["claims"]] == [
        "repository-001",
        "src.auth-001",
    ]
    listed = [r["repository_id"] for r in client.get("/api/repositories").json()]
    assert repository_id in listed


class RecordingFileGenerator:
    def __init__(self):
        self.paths = []

    def invoke(self, messages):
        chunk = json.loads(messages[1][1])
        path = chunk["path"]
        self.paths.append(path)
        first, last = chunk["lines"].split()[0].split("-")
        return FileClaimsDraft(
            claims=[
                DraftClaim(
                    title=path,
                    text=f"Source description for {path}",
                    keywords=["source"],
                    evidence=[DraftEvidence(start_line=int(first), end_line=int(last))],
                )
            ]
        )


def commit_changes(source, message):
    subprocess.run(["git", "-C", str(source), "add", "-A"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            message,
        ],
        check=True,
    )


def test_refresh_api_keeps_snapshot_available_and_only_rebuilds_affected_files(
    source_repo, monkeypatch
):
    repository_id = register()
    repository_generator = FakeRepositoryGenerator()
    ingestion.run_ingestion(
        repository_id,
        clone_url=str(source_repo),
        workers=1,
        file_generator=RecordingFileGenerator(),
        repository_generator=repository_generator,
    )
    old_repository = repositories.get_repository(repository_id)
    old_memory = repositories.get_memory(repository_id, repository=old_repository)
    auth = source_repo / "src/auth.py"
    auth.write_text(auth.read_text().replace("demo-user", "updated-user"))
    (source_repo / "src/extra.py").write_text("def extra():\n    return 1\n")
    commit_changes(source_repo, "update auth and add an unrelated helper")

    release = Event()
    finished = Event()
    run_refresh = ingestion.run_refresh
    generator = RecordingFileGenerator()

    def controlled_refresh(selected_id):
        try:
            assert release.wait(5)
            run_refresh(
                selected_id,
                clone_url=str(source_repo),
                workers=1,
                file_generator=generator,
                repository_generator=repository_generator,
            )
        finally:
            finished.set()

    monkeypatch.setattr(ingestion, "run_refresh", controlled_refresh)
    try:
        response = client.post(f"/api/repositories/{repository_id}/refresh")
        assert response.status_code == 202
        assert response.json()["status"] == "refreshing"
        assert response.json()["snapshot_id"] == old_memory.snapshot_id
        assert (
            client.get(f"/api/repositories/{repository_id}/memory").json()[
                "snapshot_id"
            ]
            == old_memory.snapshot_id
        )
    finally:
        release.set()
        assert finished.wait(5)

    summary = client.get(f"/api/repositories/{repository_id}").json()
    current = repositories.get_repository(repository_id)
    current_memory = repositories.get_memory(repository_id, repository=current)
    assert summary["status"] == "ready" and summary["error"] is None
    assert (
        summary["snapshot_id"] == current_memory.snapshot_id != old_memory.snapshot_id
    )
    assert summary["last_refresh"]["rebuilt_files"] == 3
    assert generator.paths == ["src/auth.py", "src/extra.py", "src/routes.py"]
    before = next(c for c in old_memory.claims if c.claim_id == "src.config-001")
    assert before in current_memory.claims
    assert current.root != old_repository.root
    assert "demo-user" in (old_repository.root / "src/auth.py").read_text()
    assert "updated-user" in (current.root / "src/auth.py").read_text()
    report = client.get(f"/api/repositories/{repository_id}/staleness").json()
    assert report["base_commit"] == old_memory.snapshot_id
    assert report["target_commit"] == current_memory.snapshot_id
    assert {
        claim["claim_id"] for claim in report["claims"] if claim["status"] == "stale"
    } == {
        "src.auth-001",
        "repository-001",
    }


def test_refresh_failure_keeps_previous_snapshot(source_repo, tmp_path):
    repository_id = register()
    ingest(repository_id, source_repo)
    before = repositories.get_repository(repository_id)

    ingestion.run_refresh(repository_id, clone_url=str(tmp_path / "absent"))

    assert repositories.get_repository(repository_id) == before
    summary = client.get(f"/api/repositories/{repository_id}").json()
    assert summary["status"] == "ready"
    assert "previous snapshot is still available" in summary["error"]
    assert (
        list((repositories.RUNTIME_ROOT / "versions" / repository_id).iterdir()) == []
    )


def test_refresh_can_compare_with_a_previous_snapshot_outside_the_new_branch(
    source_repo,
):
    repository_id = register()
    ingest(repository_id, source_repo)
    before = repositories.get_repository(repository_id)
    subprocess.run(
        ["git", "-C", str(source_repo), "checkout", "--quiet", "--orphan", "rewritten"],
        check=True,
    )
    auth = source_repo / "src/auth.py"
    auth.write_text(auth.read_text().replace("demo-user", "rewritten-user"))
    commit_changes(source_repo, "rewrite branch")

    ingestion.run_refresh(
        repository_id,
        clone_url=source_repo.as_uri(),
        workers=1,
        file_generator=FakeFileGenerator(),
        repository_generator=FakeRepositoryGenerator(),
    )

    summary = client.get(f"/api/repositories/{repository_id}").json()
    assert summary["error"] is None
    assert summary["snapshot_id"] != before.commit
    assert summary["last_refresh"]["base_commit"] == before.commit


def test_ingestion_enforces_size_limit(source_repo, monkeypatch):
    monkeypatch.setattr(ingestion, "MAX_ONBOARD_LINES", 5)
    repository_id = register()

    ingest(repository_id, source_repo)

    entry = added_entry(repository_id)
    assert entry["status"] == "failed"
    assert "limit is 5" in entry["error"]


def test_ingestion_reports_clone_failure(tmp_path):
    repository_id = register()

    ingest(repository_id, tmp_path / "does-not-exist")

    entry = added_entry(repository_id)
    assert entry["status"] == "failed"
    assert entry["error"].startswith("git clone failed")


def test_unfinished_job_after_restart_shows_as_failed():
    repository_id = register()
    update_added_entry(repository_id, status="onboarding")

    summary = client.get(f"/api/repositories/{repository_id}").json()

    assert summary["status"] == "failed"
    assert "Interrupted" in summary["error"]


def test_registry_file_is_valid_json_after_updates():
    register("a-b")
    register("c-d")
    update_added_entry("a-b", status="ready")

    registry = json.loads((repositories.RUNTIME_ROOT / "repositories.json").read_text())
    assert [e["status"] for e in registry["repositories"]] == ["ready", "queued"]
