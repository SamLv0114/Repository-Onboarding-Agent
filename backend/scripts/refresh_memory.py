"""Refresh a registered repository's memory against a clean target checkout."""

import argparse
import json
from pathlib import Path

from dotenv import load_dotenv
from fastapi import HTTPException

from app.onboarding.refresh import refresh_memory
from app.services.repositories import get_memory, get_repository, write_memory
from app.services.staleness import StalenessError

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository_id")
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")

    try:
        repository = get_repository(args.repository_id)
        if args.output.resolve() == repository.memory_file.resolve():
            parser.error("--output must be different from the registered source memory")
        result = refresh_memory(
            get_memory(args.repository_id, repository=repository),
            args.source_root,
            exclude=repository.exclude,
            workers=args.workers,
        )
    except HTTPException as error:
        parser.error(str(error.detail))
    except StalenessError as error:
        parser.error(str(error))

    write_memory(args.output, result.memory)
    print(
        json.dumps(
            {
                "snapshot_id": result.memory.snapshot_id,
                "rebuilt_files": result.rebuilt_files,
                "caller_files": result.caller_files,
                "output": str(args.output),
                "build_cost": (
                    result.memory.build_cost.model_dump()
                    if result.rebuilt_files
                    or result.report.base_commit != result.report.target_commit
                    else None
                ),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
