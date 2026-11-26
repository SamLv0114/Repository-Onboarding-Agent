# Repository Onboarding Agent — AMS 691

A research prototype that learns a repository once and answers questions using stored architecture claims and cited source lines.

- **Backend:** FastAPI + Pydantic + LangGraph (onboarding, versioned memory refresh, and three QA strategies)
- **Frontend:** React + TypeScript + Vite + Tailwind CSS v4 + shadcn/ui-style local components
- **Shared:** Architecture Memory JSON Schema and API contracts
- **Evaluation:** Pinned SWE-QA questions, reproducible run metadata, and blinded checklist grading.

The committed Requests pilot includes token counts and latency for 10 questions. Those answers have not been graded for correctness. The offline `demo-repo` is a separate synthetic test fixture.

## Prerequisites

- Python 3.11+ (3.12 recommended) and uv
- Node.js 20.19+ or 22.12+ and pnpm (Vite requirements may change; use a supported Node LTS)

## Run backend

```bash
cd backend
uv sync
uv run uvicorn app.main:app --reload --reload-dir app --port 8000
```

`--reload-dir app` matters: repositories added from a link are cloned under `backend/data/`, and a plain `--reload` would restart the server (and kill the onboarding job) as soon as the clone writes `.py` files.

URLs: http://localhost:8000/docs and http://localhost:8000/api/health.

The API answers with the LangGraph agent, which needs `OPENAI_API_KEY` in `backend/.env` (model: `LLM_MODEL`, default `gpt-4.1-mini`). Set `QA_ENGINE=demo` to use the offline keyword demo instead.

## Evaluation repository and memory

Evaluation repositories are pinned in `backend/data/repos.json`. The first is **requests v2.32.5**, the commit whose line numbers match the SWE-QA `requests` questions.

```bash
cd backend
uv run python -m scripts.fetch_repos          # clone into data/repos/ and check out the pinned commit
```

The pinned memory is already committed. To regenerate it for a separate experiment, run `uv run python -m scripts.onboard requests --output /tmp/requests-rebuilt.json`. Use `--max-files 3` for a trial. Onboarding makes one model call per source chunk and one repository-level call, which receives statically resolved Python call sites. Evidence ranges are checked and fingerprinted. The token counts and elapsed build time are stored in `build_cost`.

## Learn any GitHub repository

In the web app, paste a link like `https://github.com/owner/repo` into **Learn a repository**. The backend clones it into `backend/data/runtime/` (gitignored), onboards it in the background, and shows progress. When it's ready, it's selected automatically and you can ask questions. The same thing is available through the API as `POST /api/repositories {"url": ...}`; poll `GET /api/repositories/{id}` for `status` and `progress`.

- Only public `https://github.com/owner/repo` links are accepted. Cloning runs no repository code: no hooks, no submodules, no LFS, and symlinks are checked out as plain files.
- Python and JS/TS files are onboarded. `docs/`, `node_modules/`, `dist/`, `build/`, `vendor/`, minified files, and files over 300 KB are skipped.
- Repositories with more than 60,000 lines of source are refused to cap cost (about $0.03 of gpt-4.1-mini per 10k lines). Raise the limit with `MAX_ONBOARD_LINES` in `backend/.env`.
- One repository is onboarded at a time; others wait in the queue.

## Check staleness and refresh memory

For a repository added in the web app, select **Refresh from GitHub** to compare the current memory with the latest default-branch commit. The app continues serving the previous snapshot until the refreshed source and memory are ready. If the update succeeds, the app reports how many claims it flagged and how many source files it rebuilt. `GET /api/repositories/{id}/staleness` returns the per-claim report from the last successful refresh.

To reproduce the evidence check on Requests without a model call:

```bash
cd backend
git -C data/repos/requests fetch origin tag v2.33.0
uv run python -m scripts.check_staleness requests --target v2.33.0 \
  --output /tmp/requests-staleness.json
```

The checker compares committed source, remaps ranges that moved, and distinguishes changed evidence from evidence it cannot verify. It keeps the pinned checkout and original memory intact. A hash check establishes whether the cited text survived; reviewing claim semantics still matters.

To build the new memory, use a separate, clean checkout of the target commit. This step uses the configured model:

```bash
git -C data/repos/requests worktree add --detach /tmp/requests-v2.33.0 v2.33.0
uv run python -m scripts.refresh_memory requests \
  --source-root /tmp/requests-v2.33.0 --output /tmp/requests-v2.33.0-memory.json
```

Refresh rebuilds changed and added source files and files containing affected direct callers identified by the Python call graph. It reuses verified file claims elsewhere and rebuilds the repository summary. The graph covers statically resolvable calls; dynamic dispatch is outside its scope.

## Run and grade the benchmark

```bash
cd backend
uv run python -m evals.run_memory_vs_cold --repeats 3 --max-search-steps 12
```

The runner compares all 48 Requests questions in `memory_first`, `cold_search`, and `memory_only`. It verifies the pinned source and records per-answer citations, token counts, latency, and search-budget exhaustion. Use `--limit 10` for a smoke run, and a higher `--max-search-steps` to check how sensitive the comparison is to the search budget. Running the benchmark requires a configured model.

Use the following commands to grade the saved pilot without model calls. The same workflow accepts a full benchmark JSONL; the default rubric covers all 48 questions.

```bash
PILOT=evals/results/requests-20261022-124045.jsonl
uv run python -m evals.grade_answers prepare "$PILOT" --output-dir /tmp/requests-pilot-grades
# Give only grading-sheet.jsonl to the reviewer. Mark each criterion and citation support true or false.
uv run python -m evals.grade_answers summarize "$PILOT" \
  --sheet /tmp/requests-pilot-grades/grading-sheet.jsonl \
  --key /tmp/requests-pilot-grades/grading-key.json
```

## Run frontend (second terminal)

```bash
cd frontend
pnpm install
pnpm run dev
```

Open http://localhost:5173. The Vite dev proxy forwards `/api` calls to `http://localhost:8000`.

## Run tests

```bash
cd backend
uv run pytest -q
```

And to verify frontend types/build after dependencies are installed:

```bash
cd frontend
pnpm run build
```

## Current API

- `GET /api/health` — simple health check
- `GET /api/repositories` — list available repositories and their job status
- `GET /api/repositories/{repository_id}/memory` — display architecture memory
- `POST /api/repositories` — learn a GitHub repository from its link (runs in the background)
- `GET /api/repositories/{repository_id}` — current snapshot, status, and progress
- `POST /api/repositories/{repository_id}/refresh` — start an incremental refresh for a repository added by link
- `GET /api/repositories/{repository_id}/staleness` — claim-level evidence report for the last successful refresh
- `POST /api/qa/ask` — `memory_first`, `cold_search`, or `memory_only`; returns route, validated citations, answer status, and usage. `max_search_steps` controls the budget for both cold search and fallback.
- `GET /api/benchmarks/summary` — publication status for graded benchmark results

Example:

```bash
curl -s -X POST http://localhost:8000/api/qa/ask \
  -H 'Content-Type: application/json' \
  -d '{"repository_id":"demo-repo","question":"Where is authentication implemented?","strategy":"memory_first"}'
```

## Project layout

```text
backend/
  app/
    api/routes/             health, repositories, qa, benchmarks
    agents/                 QA graph (memory first) + cold-search tool agent
    onboarding/             exploration, Python call graph, claim generation, refresh
    models/                 Pydantic data contracts
    services/               repository registry, retrieval, answering, citation and version checks
    main.py                 FastAPI app + CORS
  data/demo_repo/           toy codebase for deterministic development
  data/architecture_memory.json   hand-written memory for demo_repo (test fixture)
  data/repos.json           pinned evaluation repositories
  data/memory/              generated memory, one file per repository@commit
  scripts/                  fetch_repos, onboard, check_staleness, refresh_memory
  evals/                    fixed benchmark, run metadata, and grading tools
  tests/                    FastAPI integration tests
frontend/
  src/components/ui/       locally defined shadcn-style primitives
  src/features/            chat, memory and benchmark screens
  src/lib/                 typed API client
shared/schemas/           JSON Schema contracts
```
