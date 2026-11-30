"""Published benchmark results, as written by `python -m evals.publish`.

The route only serves that committed file; it computes nothing, so the app
can never show a number that is not in the published results.
"""

import json

from fastapi import APIRouter

from app.services.repositories import DATA_ROOT

router = APIRouter(prefix="/benchmarks", tags=["benchmarks"])

PUBLISHED_RESULTS = DATA_ROOT / "benchmarks" / "requests.json"


def published_summary() -> dict:
    path = PUBLISHED_RESULTS
    if not path.is_file():
        return {
            "available": False,
            "message": "No benchmark results are published yet. "
            "Run python -m evals.publish after grading.",
            "results": None,
        }
    results = json.loads(path.read_text(encoding="utf-8"))
    return {
        "available": True,
        "message": f"Published {results['published_on']} from committed result "
        "files; see sources for each file and its SHA-256.",
        "results": results,
    }


@router.get("/summary")
def benchmark_summary() -> dict:
    return published_summary()
