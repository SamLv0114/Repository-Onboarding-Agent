import subprocess

import pytest

from evals.grading_spreadsheet import GradingSpreadsheetError, read_sheet
from evals.staleness_labels import (
    LABEL_SHEET,
    changes_near,
    describe_claim,
    read_labels,
    score,
    select_claims,
    write_label_workbook,
)

BASE = "".join(f"line {n}\n" for n in range(1, 41))


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (tmp_path / "mod.py").write_text(BASE)
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    # Change line 30 only; lines 5-8 are untouched.
    (tmp_path / "mod.py").write_text(BASE.replace("line 30\n", "line thirty\n"))
    git("commit", "-qam", "target")
    return tmp_path, base, git("rev-parse", "HEAD")


def claim(claim_id, start, end, path="mod.py"):
    return {
        "claim_id": claim_id,
        "title": f"Title {claim_id}",
        "text": "Text.",
        "evidence": [{"path": path, "start_line": start, "end_line": end}],
    }


def test_changes_near_reports_only_hunks_touching_the_range(repo):
    root, base, target = repo

    assert "line thirty" in changes_near(root, base, target, "mod.py", 29, 31)
    assert changes_near(root, base, target, "mod.py", 5, 8) == (
        "No changes inside this range at the target."
    )


def test_describe_claim_shows_base_code_and_changes(repo):
    root, base, target = repo
    report = {"deleted_paths": [], "renamed_paths": {}}

    code, changes = describe_claim(claim("c1", 29, 30), root, base, target, report)

    assert "   29| line 29" in code and "   30| line 30" in code
    assert "+line thirty" in changes


def test_select_claims_takes_every_stale_and_samples_valid_by_stratum():
    memory = {
        "claims": [claim(f"a{n}", 1, 2) for n in range(6)]
        + [claim(f"b{n}", 1, 2, path="other.py") for n in range(6)]
    }
    report = {
        "changed_paths": ["mod.py"],
        "deleted_paths": [],
        "claims": [
            {"claim_id": "a0", "status": "stale"},
            *({"claim_id": f"a{n}", "status": "valid"} for n in range(1, 6)),
            *({"claim_id": f"b{n}", "status": "valid"} for n in range(6)),
        ],
    }

    chosen, sizes = select_claims(report, memory, 2, 3, seed=0)

    assert sizes == {"stale": 1, "valid_changed": 5, "valid_other": 6}
    strata = [stratum for _, stratum in chosen]
    assert strata.count("stale") == 1
    assert strata.count("valid_changed") == 2
    assert strata.count("valid_other") == 3
    assert chosen == select_claims(report, memory, 2, 3, seed=0)[0]


def items():
    return [
        {"label_id": f"L00{n}", "claim": "c", "code": "x", "changes": "y"}
        for n in (1, 2, 3)
    ]


def test_workbook_round_trip_hides_the_checker_verdict(tmp_path):
    workbook = tmp_path / "labels.xlsx"
    write_label_workbook(
        items(),
        workbook,
        base="v1",
        target="v2",
        compare_url="https://example.com/compare",
        labels={"L001": ("N", "version moved"), "L002": ("y", ""), "L003": ("?", "")},
    )

    labels = read_labels(workbook)

    assert labels == {
        "L001": ("N", "version moved"),
        "L002": ("Y", ""),
        "L003": ("?", ""),
    }
    text = str(read_sheet(workbook, LABEL_SHEET))
    assert "stale" not in text and "valid" not in text


def test_score_reports_precision_and_extrapolated_recall():
    key = {
        "stratum_sizes": {"stale": 4, "valid_changed": 10, "valid_other": 100},
        "items": {
            "L1": {"stratum": "stale"},
            "L2": {"stratum": "stale"},
            "L3": {"stratum": "stale"},
            "L4": {"stratum": "stale"},
            "L5": {"stratum": "valid_changed"},
            "L6": {"stratum": "valid_changed"},
            "L7": {"stratum": "valid_other"},
        },
    }
    labels = {
        "L1": ("N", ""),
        "L2": ("Y", ""),
        "L3": ("Y", ""),
        "L4": ("?", ""),
        "L5": ("N", ""),
        "L6": ("Y", ""),
        "L7": ("Y", ""),
    }

    result = score(key, labels)

    assert result["stale_precision"] == pytest.approx(1 / 3)  # "?" excluded
    assert result["valid_outdated_rate"] == {"valid_changed": 0.5, "valid_other": 0.0}
    assert result["estimated_outdated_valid_claims"] == 5.0
    assert result["estimated_stale_recall"] == pytest.approx(1 / 6, abs=1e-4)

    with pytest.raises(GradingSpreadsheetError):
        score(key, {**labels, "L7": ("maybe", "")})


def test_already_wrong_claims_are_memory_errors_not_staleness():
    key = {
        "stratum_sizes": {"stale": 2, "valid_changed": 10, "valid_other": 10},
        "items": {
            "L1": {"stratum": "stale"},
            "L2": {"stratum": "stale"},
            "L3": {"stratum": "valid_changed"},
            "L4": {"stratum": "valid_other"},
        },
    }
    labels = {"L1": ("N", ""), "L2": ("N", ""), "L3": ("N", ""), "L4": ("Y", "")}

    result = score(key, labels, already_wrong={"L2", "L3"})

    assert result["stale_precision"] == 0.5
    assert result["valid_outdated_rate"] == {"valid_changed": 0.0, "valid_other": 0.0}
    assert result["estimated_stale_recall"] == 1.0
    assert result["memory_errors_at_base"] == {"stale": ["L2"], "valid_changed": ["L3"]}
    assert result["memory_error_rate_in_sample"] == 0.5
    with pytest.raises(GradingSpreadsheetError):
        score(key, labels, already_wrong={"L4"})  # labeled Y, not N
