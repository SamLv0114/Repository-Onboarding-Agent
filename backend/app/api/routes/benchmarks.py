from fastapi import APIRouter

router = APIRouter(prefix="/benchmarks", tags=["benchmarks"])


@router.get("/summary")
def benchmark_summary() -> dict:
    return {
        "available": False,
        "message": "No graded benchmark results are published in the app.",
        "metrics": [],
    }
