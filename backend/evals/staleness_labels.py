"""Check the staleness checker against human labels.

`prepare` samples claims from a staleness report (every stale claim plus a
stratified sample of valid ones), and writes a blind workbook: each row
shows a claim, its cited code at the base commit, and the Git changes that
touch that code at the target. The labeler marks whether the claim is still
accurate; the checker's verdict stays in a separate key.

`score` reads the filled workbook and reports how well "stale" predicts
"no longer accurate": precision on the stale claims, and a miss rate on the
valid sample, extrapolated to all valid claims by stratum.

  python -m evals.staleness_labels prepare REPORT.json --output-dir DIR
  python -m evals.staleness_labels score DIR/labels.xlsx --key DIR/label-key.json
"""

import argparse
import hashlib
import json
import random
import re
import subprocess
from pathlib import Path

from evals.grading_spreadsheet import (
    BODY,
    HEADER,
    ID_STYLE,
    INPUT,
    NOTE_INPUT,
    PLAIN,
    TITLE,
    GradingSpreadsheetError,
    read_sheet,
    row_height,
    row_xml,
    text_cell,
    worksheet_xml,
    write_package,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
LABEL_SHEET = "Labels"
EXAMPLE_ID = "EXAMPLE"
MAX_CODE_LINES = 60
CONTEXT = 3
COLUMNS = [
    ("ID", 7),
    ("Claim", 48),
    ("Cited code (base)", 70),
    ("Changes at target", 70),
    ("Still accurate?", 10),
    ("Notes", 28),
]
CHOICES = ("Y", "N", "?")

INSTRUCTIONS = [
    ("Staleness labeling", TITLE),
    ("", PLAIN),
    (
        "Each row on the Labels sheet is a claim that an architecture memory made "
        "about the requests code base at {base}. Decide whether the claim is still "
        "accurate at {target}.",
        PLAIN,
    ),
    (
        "1. Read the claim, the code it cites (as it was at {base}), and the Git "
        "changes that touch that code at {target}.",
        PLAIN,
    ),
    (
        "2. Mark Y if every statement in the claim is still true at {target}. "
        "Moved lines, reformatting or edits that do not affect what the claim says "
        "keep it accurate.",
        PLAIN,
    ),
    (
        "3. Mark N if any statement is now false: changed behavior, a removed or "
        "renamed name, a different value, or a version number that moved on.",
        PLAIN,
    ),
    (
        "4. Mark ? only if the material shown is not enough to decide. The full "
        "diff is at {compare_url}.",
        PLAIN,
    ),
    (
        "5. A changed line does not by itself make a claim wrong, and an unchanged "
        "line does not by itself make it right. Judge what the claim says.",
        PLAIN,
    ),
    ("6. Row 2 (EXAMPLE) shows a filled row and is not scored.", PLAIN),
    ("", PLAIN),
]

EXAMPLE = {
    "claim": "Session.send merges per-session hooks (example)\n"
    "Session.send dispatches the 'response' hook after every request and "
    "returns the hooked response.",
    "code": "  740| r = dispatch_hook('response', hooks, r, **kwargs)",
    "changes": "No changes inside this range at the target.",
    "label": "Y",
    "notes": "Only a docstring above it changed.",
}


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def file_at(root: Path, commit: str, path: str) -> list[str] | None:
    try:
        return git(root, "show", f"{commit}:{path}").splitlines()
    except subprocess.CalledProcessError:
        return None


def numbered(lines: list[str], start: int, end: int) -> str:
    shown_end = min(end, start + MAX_CODE_LINES - 1)
    text = "\n".join(
        f"{n:>5}| {line}" for n, line in enumerate(lines[start - 1 : shown_end], start)
    )
    if shown_end < end:
        text += f"\n(... {end - shown_end} more lines)"
    return text


HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def changes_near(
    root: Path, base: str, target: str, path: str, start: int, end: int
) -> str:
    """Diff hunks of `path` that touch base lines start..end (with context)."""
    diff = git(root, "diff", f"-U{CONTEXT}", base, target, "--", path)
    if not diff:
        return "No changes to this file at the target."
    hunks, current, keep = [], [], False
    for line in diff.splitlines():
        match = HUNK.match(line)
        if match:
            if current and keep:
                hunks.append("\n".join(current))
            old_start = int(match.group(1))
            old_count = int(match.group(2) or 1)
            old_end = old_start + max(old_count, 1) - 1
            keep = old_start <= end and start <= old_end
            current = [line]
        elif current:
            current.append(line)
    if current and keep:
        hunks.append("\n".join(current))
    return "\n".join(hunks) or "No changes inside this range at the target."


def describe_claim(
    claim: dict, root: Path, base: str, target: str, report: dict
) -> tuple[str, str]:
    """(cited code at base, changes at target) for every evidence pointer."""
    code_parts, change_parts = [], []
    cache: dict[str, list[str] | None] = {}
    for pointer in claim["evidence"]:
        path, start, end = pointer["path"], pointer["start_line"], pointer["end_line"]
        header = f"{path} lines {start}-{end}"
        if path not in cache:
            cache[path] = file_at(root, base, path)
        lines = cache[path]
        code_parts.append(
            f"{header}\n{numbered(lines, start, end)}"
            if lines
            else f"{header}\n(unreadable)"
        )
        if path in report["deleted_paths"]:
            change = "File removed at the target."
        elif path in report["renamed_paths"]:
            change = f"File renamed to {report['renamed_paths'][path]} at the target."
        else:
            change = changes_near(root, base, target, path, start, end)
        change_parts.append(f"{header}\n{change}")
    return "\n\n".join(code_parts), "\n\n".join(change_parts)


def select_claims(
    report: dict, memory: dict, valid_changed: int, valid_other: int, seed: int
) -> tuple[list[tuple[str, str]], dict[str, int]]:
    """[(claim_id, stratum)] and the size of each stratum in the full report."""
    claims = {claim["claim_id"]: claim for claim in memory["claims"]}
    changed = set(report["changed_paths"]) | set(report["deleted_paths"])
    strata: dict[str, list[str]] = {"stale": [], "valid_changed": [], "valid_other": []}
    for check in report["claims"]:
        claim_id, status = check["claim_id"], check["status"]
        if status == "stale":
            strata["stale"].append(claim_id)
        elif status == "valid":
            paths = {pointer["path"] for pointer in claims[claim_id]["evidence"]}
            key = "valid_changed" if paths & changed else "valid_other"
            strata[key].append(claim_id)
    rng = random.Random(seed)
    chosen = [(claim_id, "stale") for claim_id in strata["stale"]]
    for name, size in (("valid_changed", valid_changed), ("valid_other", valid_other)):
        pool = strata[name]
        chosen += [(c, name) for c in rng.sample(pool, min(size, len(pool)))]
    rng.shuffle(chosen)
    return chosen, {name: len(ids) for name, ids in strata.items()}


def label_rows(items: list[dict], labels: dict[str, tuple[str, str]] | None) -> list:
    widths = dict(COLUMNS)
    rows = [
        row_xml(
            1,
            [
                text_cell(f"{chr(65 + i)}1", header, HEADER)
                for i, (header, _) in enumerate(COLUMNS)
            ],
            30,
        )
    ]
    validation = []

    def add(number, label_id, claim, code, changes, label, notes):
        cells = [
            text_cell(f"A{number}", label_id, ID_STYLE),
            text_cell(f"B{number}", claim, BODY),
            text_cell(f"C{number}", code, BODY),
            text_cell(f"D{number}", changes, BODY),
            text_cell(f"E{number}", label, INPUT)
            if label
            else f'<c r="E{number}" s="{INPUT}"/>',
            text_cell(f"F{number}", notes, NOTE_INPUT),
        ]
        validation.append(f"E{number}")
        height = row_height(
            [
                (claim, widths["Claim"]),
                (code, widths["Cited code (base)"]),
                (changes, widths["Changes at target"]),
            ]
        )
        rows.append(row_xml(number, cells, height))

    add(
        2,
        EXAMPLE_ID,
        EXAMPLE["claim"],
        EXAMPLE["code"],
        EXAMPLE["changes"],
        EXAMPLE["label"],
        EXAMPLE["notes"],
    )
    for number, item in enumerate(items, start=3):
        label, notes = (labels or {}).get(item["label_id"], ("", ""))
        add(
            number,
            item["label_id"],
            item["claim"],
            item["code"],
            item["changes"],
            label,
            notes,
        )
    return rows, validation


def write_label_workbook(
    items: list[dict],
    output: Path,
    *,
    base: str,
    target: str,
    compare_url: str,
    labels: dict[str, tuple[str, str]] | None = None,
) -> None:
    """`labels` pre-fills {label_id: (Y/N/?, notes)}; used by tests."""
    fields = {"base": base, "target": target, "compare_url": compare_url}
    instructions = [
        row_xml(
            n,
            [text_cell(f"A{n}", text.format(**fields), style)] if text else [],
            row_height([(text.format(**fields), 90)]) if text else None,
        )
        for n, (text, style) in enumerate(INSTRUCTIONS, start=1)
    ]
    rows, validation = label_rows(items, labels)
    write_package(
        output,
        [
            ("Instructions", worksheet_xml(instructions, [90], selected=True)),
            (
                LABEL_SHEET,
                worksheet_xml(
                    rows,
                    [width for _, width in COLUMNS],
                    freeze="B2",
                    validation_ranges=validation,
                    choices=CHOICES,
                    choices_help="Enter Y (still accurate), N (no longer) or ?.",
                ),
            ),
        ],
    )


def read_labels(workbook: Path) -> dict[str, tuple[str, str]]:
    cells = read_sheet(workbook, LABEL_SHEET)
    header = {str(v).strip(): k for k, v in cells.get(1, {}).items()}
    for name in ("ID", "Still accurate?"):
        if name not in header:
            raise GradingSpreadsheetError(f"Labels sheet is missing column {name!r}.")
    labels = {}
    for number, row in cells.items():
        label_id = str(row.get(header["ID"]) or "").strip()
        if number == 1 or not label_id or label_id == EXAMPLE_ID:
            continue
        value = str(row.get(header["Still accurate?"]) or "").strip().upper()
        notes = str(row.get(header.get("Notes", ""), "") or "").strip()
        labels[label_id] = (value, notes)
    return labels


def score(
    key: dict,
    labels: dict[str, tuple[str, str]],
    already_wrong: set[str] = frozenset(),
) -> dict:
    """Checker quality against human labels.

    `already_wrong` lists label ids the human marked N because the claim was
    false at the base commit too. Those are memory errors, not staleness: they
    count as unchanged-by-the-update here and are reported separately.
    """
    unknown = sorted(already_wrong - set(key["items"]))
    not_n = sorted(i for i in already_wrong & set(labels) if labels[i][0] != "N")
    if unknown or not_n:
        raise GradingSpreadsheetError(
            f"--already-wrong ids must be labeled N: unknown {unknown}, not N {not_n}"
        )
    memory_errors = {
        stratum: sorted(
            i for i in already_wrong if key["items"][i]["stratum"] == stratum
        )
        for stratum in {key["items"][i]["stratum"] for i in already_wrong}
    }
    labels = {
        label_id: (("Y", notes) if label_id in already_wrong else (value, notes))
        for label_id, (value, notes) in labels.items()
    }
    problems = [
        f"{label_id}: {labels.get(label_id, ('missing',))[0] or 'empty'}"
        for label_id in key["items"]
        if labels.get(label_id, ("",))[0] not in CHOICES
    ]
    if problems:
        raise GradingSpreadsheetError(
            f"{len(problems)} label(s) are not Y, N or ?: " + ", ".join(problems[:20])
        )
    per_stratum: dict[str, dict[str, int]] = {}
    for label_id, item in key["items"].items():
        counts = per_stratum.setdefault(item["stratum"], {"Y": 0, "N": 0, "?": 0})
        counts[labels[label_id][0]] += 1

    def outdated_rate(counts):
        decided = counts["Y"] + counts["N"]
        return counts["N"] / decided if decided else None

    stale = per_stratum.get("stale", {"Y": 0, "N": 0, "?": 0})
    estimated_missed = 0.0
    for name in ("valid_changed", "valid_other"):
        rate = outdated_rate(per_stratum.get(name, {"Y": 0, "N": 0, "?": 0}))
        if rate is not None:
            estimated_missed += rate * key["stratum_sizes"][name]
    flagged_outdated = stale["N"]
    estimated_outdated = flagged_outdated + estimated_missed
    return {
        "labels": per_stratum,
        "stratum_sizes": key["stratum_sizes"],
        # Of the claims the checker flagged stale, how many are really outdated.
        "stale_precision": outdated_rate(stale),
        # Valid claims a human says are outdated, scaled up to each stratum.
        "valid_outdated_rate": {
            name: outdated_rate(per_stratum[name])
            for name in ("valid_changed", "valid_other")
            if name in per_stratum
        },
        "estimated_outdated_valid_claims": round(estimated_missed, 1),
        # Share of all outdated claims that the checker flagged (estimate).
        "estimated_stale_recall": (
            round(flagged_outdated / estimated_outdated, 4)
            if estimated_outdated
            else None
        ),
        # Claims already false at the base commit, by stratum.
        "memory_errors_at_base": memory_errors,
        "memory_error_rate_in_sample": round(len(already_wrong) / len(key["items"]), 4),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_parser = commands.add_parser("prepare", help="Write the labeling packet")
    prepare_parser.add_argument("report", type=Path)
    prepare_parser.add_argument("--output-dir", type=Path, required=True)
    prepare_parser.add_argument("--repository", default="requests")
    prepare_parser.add_argument("--base-label", default="v2.32.5")
    prepare_parser.add_argument("--target-label", default="v2.33.0")
    prepare_parser.add_argument("--valid-changed", type=int, default=16)
    prepare_parser.add_argument("--valid-other", type=int, default=15)
    prepare_parser.add_argument("--seed", type=int, default=0)
    score_parser = commands.add_parser("score", help="Score a filled workbook")
    score_parser.add_argument("workbook", type=Path)
    score_parser.add_argument("--key", type=Path, required=True)
    score_parser.add_argument("--output", type=Path)
    score_parser.add_argument(
        "--already-wrong",
        default="",
        help="Comma-separated label ids marked N because the claim was already "
        "false at the base commit (memory errors, not staleness)",
    )
    args = parser.parse_args()

    if args.command == "prepare":
        from app.services.repositories import get_memory, get_repository

        workbook = args.output_dir / "labels.xlsx"
        key_path = args.output_dir / "label-key.json"
        if workbook.exists() or key_path.exists():
            parser.error(f"A labeling packet already exists in {args.output_dir}.")
        report = json.loads(args.report.read_text(encoding="utf-8"))
        repository = get_repository(args.repository)
        memory = get_memory(args.repository, repository=repository).model_dump()
        if memory["snapshot_id"] != report["base_commit"]:
            parser.error("The report's base commit does not match the memory.")
        chosen, sizes = select_claims(
            report, memory, args.valid_changed, args.valid_other, args.seed
        )
        claims = {claim["claim_id"]: claim for claim in memory["claims"]}
        items, key_items = [], {}
        for n, (claim_id, stratum) in enumerate(chosen, start=1):
            label_id = f"L{n:03d}"
            claim = claims[claim_id]
            code, changes = describe_claim(
                claim,
                repository.root,
                report["base_commit"],
                report["target_commit"],
                report,
            )
            items.append(
                {
                    "label_id": label_id,
                    "claim": f"{claim['title']}\n{claim['text']}",
                    "code": code,
                    "changes": changes,
                }
            )
            key_items[label_id] = {"claim_id": claim_id, "stratum": stratum}
        url = repository.url.removesuffix(".git")
        compare_url = f"{url}/compare/{args.base_label}...{args.target_label}"
        write_label_workbook(
            items,
            workbook,
            base=args.base_label,
            target=args.target_label,
            compare_url=compare_url,
        )
        key = {
            "report_sha256": hashlib.sha256(args.report.read_bytes()).hexdigest(),
            "base_commit": report["base_commit"],
            "target_commit": report["target_commit"],
            "stratum_sizes": sizes,
            "items": key_items,
        }
        key_path.write_text(json.dumps(key, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {len(items)} claims to {workbook} (key: {key_path})")
        print(f"Strata in the full report: {sizes}")
    else:
        key = json.loads(args.key.read_text(encoding="utf-8"))
        try:
            already_wrong = {
                i.strip() for i in args.already_wrong.split(",") if i.strip()
            }
            result = score(key, read_labels(args.workbook), already_wrong)
        except GradingSpreadsheetError as error:
            parser.exit(1, f"error: {error}\n")
        text = json.dumps(result, indent=2)
        if args.output:
            args.output.write_text(text + "\n", encoding="utf-8")
        print(text)


if __name__ == "__main__":
    main()
