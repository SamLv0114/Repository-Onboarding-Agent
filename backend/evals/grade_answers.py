"""Prepare and score blinded, human-graded correctness checklists.

`prepare` writes a review sheet and a separate answer key. Give the reviewer
only the sheet. Set each `met` field and `citations_support_answer` on the
sheet to true or false before running `summarize`. Failed or abstained
attempts receive no correctness credit automatically.
"""

import argparse
import hashlib
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path

REQUESTS_RUBRIC = Path(__file__).parent / "data" / "requests_rubric.json"
SHEET_NAME = "grading-sheet.jsonl"
KEY_NAME = "grading-key.json"


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def was_answered(record: dict) -> bool:
    return "error" not in record and record.get("answer_status") == "answered"


def validate_rubric(records: list[dict], rubric: dict[str, list[str]]) -> None:
    if not records:
        raise ValueError("No attempts in the results file.")
    if not isinstance(rubric, dict):
        raise ValueError("The rubric must be a JSON object keyed by question index.")
    indices = {record["question_index"] for record in records}
    missing = sorted(index for index in indices if not rubric.get(str(index)))
    if missing:
        raise ValueError(f"Missing checklist criteria for question indices {missing}.")
    for index in indices:
        criteria = rubric[str(index)]
        if not isinstance(criteria, list) or any(
            not isinstance(item, str) or not item.strip() for item in criteria
        ):
            raise ValueError(
                f"Question {index} must have a list of nonempty rubric strings."
            )


def answer_context(record: dict) -> dict:
    return {field: record[field] for field in ("question", "answer", "citations")}


def prepare(
    results: Path, rubric: dict[str, list[str]], output_dir: Path, seed: int
) -> tuple[Path, Path]:
    records = load_jsonl(results)
    validate_rubric(records, rubric)
    answer_indices = [
        index for index, record in enumerate(records) if was_answered(record)
    ]
    random.Random(seed).shuffle(answer_indices)
    ids = {
        f"A{index:04d}": position
        for index, position in enumerate(answer_indices, start=1)
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    sheet = output_dir / SHEET_NAME
    key = output_dir / KEY_NAME
    if sheet.exists() or key.exists():
        raise ValueError(f"A grading packet already exists in {output_dir}.")
    with sheet.open("x", encoding="utf-8") as file:
        for grade_id, position in ids.items():
            record = records[position]
            row = {
                "grade_id": grade_id,
                **answer_context(record),
                "checklist": [
                    {"criterion": item, "met": None}
                    for item in rubric[str(record["question_index"])]
                ],
                "citations_support_answer": None,
            }
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
    with key.open("x", encoding="utf-8") as file:
        json.dump(
            {"results_sha256": digest(results), "ids": ids, "rubric": rubric},
            file,
            indent=2,
        )
        file.write("\n")
    return sheet, key


def completed_grades(
    records: list[dict], sheet: Path, key: dict
) -> dict[int, tuple[float, bool]]:
    grades = {}
    for row in load_jsonl(sheet):
        grade_id = row["grade_id"]
        if grade_id not in key["ids"] or key["ids"][grade_id] in grades:
            raise ValueError(f"Unknown or duplicate grade ID {grade_id}.")
        index = key["ids"][grade_id]
        record = records[index]
        criteria = key["rubric"][str(record["question_index"])]
        if (
            answer_context(row) != answer_context(record)
            or [item["criterion"] for item in row["checklist"]] != criteria
        ):
            raise ValueError(f"Answer, context or rubric changed for {grade_id}.")
        outcomes = [item["met"] for item in row["checklist"]]
        citation_support = row["citations_support_answer"]
        if any(type(outcome) is not bool for outcome in (*outcomes, citation_support)):
            raise ValueError(f"All grades must be marked true or false for {grade_id}.")
        grades[index] = (statistics.mean(outcomes), citation_support)
    if set(grades) != {index for index, row in enumerate(records) if was_answered(row)}:
        raise ValueError("The grading sheet must cover every answered attempt.")
    return grades


def summarize(results: Path, sheet: Path, key_path: Path) -> dict:
    key = json.loads(key_path.read_text(encoding="utf-8"))
    if key["results_sha256"] != digest(results):
        raise ValueError("Results do not match the grading packet.")
    records = load_jsonl(results)
    grades = completed_grades(records, sheet, key)
    by_strategy = defaultdict(list)
    for index, row in enumerate(records):
        by_strategy[row["strategy"]].append(index)
    strategies = {}
    for strategy, indices in sorted(by_strategy.items()):
        answered = [grades[index] for index in indices if index in grades]
        errors = sum(
            "error" in records[index]
            or records[index].get("answer_status") == "generation_error"
            for index in indices
        )
        facts = [grades.get(index, (0, False))[0] for index in indices]
        strategies[strategy] = {
            "attempted": len(indices),
            "answered": len(answered),
            "errors": errors,
            "abstained_or_invalid": len(indices) - len(answered) - errors,
            "checklist_accuracy": round(statistics.mean(facts), 4),
            "all_criteria_met_rate": round(
                statistics.mean(score == 1 for score in facts), 4
            ),
            "citation_support_rate_among_answers": (
                round(statistics.mean(supported for _, supported in answered), 4)
                if answered
                else None
            ),
        }
    return {"results_sha256": key["results_sha256"], "strategies": strategies}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_parser = commands.add_parser(
        "prepare", help="Create a blinded grading packet"
    )
    prepare_parser.add_argument("results", type=Path)
    prepare_parser.add_argument("--rubric", type=Path, default=REQUESTS_RUBRIC)
    prepare_parser.add_argument("--output-dir", type=Path, required=True)
    prepare_parser.add_argument("--seed", type=int, default=0)
    summarize_parser = commands.add_parser(
        "summarize", help="Summarize completed human grades"
    )
    summarize_parser.add_argument("results", type=Path)
    summarize_parser.add_argument("--sheet", type=Path, required=True)
    summarize_parser.add_argument("--key", type=Path, required=True)
    summarize_parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            rubric = json.loads(args.rubric.read_text(encoding="utf-8"))
            sheet, key = prepare(args.results, rubric, args.output_dir, args.seed)
            print(f"Reviewer sheet: {sheet}\nPrivate answer key: {key}")
        else:
            report = json.dumps(summarize(args.results, args.sheet, args.key), indent=2)
            if args.output is not None:
                args.output.write_text(report + "\n", encoding="utf-8")
            print(report)
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
