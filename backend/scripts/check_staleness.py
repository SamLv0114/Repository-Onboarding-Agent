"""Compare repository memory with a newer commit, without switching branches."""

import argparse
from pathlib import Path

from fastapi import HTTPException

from app.services.repositories import get_memory, get_repository
from app.services.staleness import StalenessError, compare_memory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository_id")
    parser.add_argument(
        "--target", required=True, help="A commit or a fetched branch/tag"
    )
    parser.add_argument(
        "--repo-root", type=Path, help="Use this Git checkout for the comparison"
    )
    parser.add_argument(
        "--output", type=Path, help="Write the JSON report to this path"
    )
    args = parser.parse_args()

    try:
        repository = get_repository(args.repository_id)
        memory = get_memory(args.repository_id, repository=repository)
    except HTTPException as error:
        parser.error(str(error.detail))

    try:
        report = compare_memory(memory, args.repo_root or repository.root, args.target)
    except StalenessError as error:
        parser.error(
            f"{error}. Make sure both commits are available in the Git checkout."
        )

    payload = report.model_dump_json(indent=2, exclude_none=True)
    if args.output is None:
        print(payload)
    elif args.output.resolve() == repository.memory_file.resolve():
        parser.error(
            "Choose a report output path different from the source memory file"
        )
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
