# Repository Onboarding Agent — AMS 691

A research prototype that learns a repository once and answers questions using stored architecture claims and cited source lines.

- **Backend:** FastAPI + Pydantic + LangGraph (onboarding, versioned memory refresh, and three QA strategies)
- **Frontend:** React + TypeScript + Vite + Tailwind CSS v4 + shadcn/ui-style local components
- **Shared:** Architecture Memory JSON Schema and API contracts
- **Evaluation:** Pinned SWE-QA questions, reproducible run metadata, and blinded checklist grading.

The final results compare three strategies on the 48 SWE-QA questions for Requests v2.32.5 (432 attempts). Answers from the first repeat are graded, and the staleness checker is evaluated on the v2.33.0 release. The app's **Benchmark** page shows the results. The offline `demo-repo` is a separate synthetic test fixture.

## Repository and frozen version

- Repository: https://github.com/SamLv0114/Repository-Onboarding-Agent
- Frozen version for the final report: `main` at `bb6c4ed` (merge of PR #6). Later commits change only documentation.
- Benchmark code: the reported runs used application commit `54ffe68` with a clean tree. Each `*.summary.json` file records that commit together with the memory and dataset SHA-256.
- Evaluated repository: `psf/requests` v2.32.5, commit `b25c87d7cb8d6a18a37fa12442b5f883f9e41741`, pinned in `backend/data/repos.json`. The staleness study targets v2.33.0, commit `bc04dfd6dad4cb02cd92f5daa81eb562d280a761`.

## Architecture and execution path

Onboarding runs once per repository snapshot:

1. `app/onboarding/explore.py` lists source files and reads the README and recent history. It cuts files into chunks of at most 400 lines at definition boundaries.
2. `app/onboarding/generate.py` makes one model call per chunk to write claims. It keeps only evidence ranges that lie inside the chunk, then stores a SHA-256 for each range. A final call writes repository-level claims, with help from the Python call graph in `app/onboarding/call_graph.py`.
3. The memory is saved as `backend/data/memory/<repo>@<commit>.json` together with its build cost.

Each question follows the LangGraph in `app/agents/qa_graph.py`:

1. `retrieve_memory` ranks claims (`app/services/retrieval.py`) and re-reads their evidence, dropping any claim whose hash no longer matches.
2. `answer_from_memory` makes one model call (`app/services/answering.py`) that either answers with cited evidence IDs or declines.
3. On a decline, `search` runs the tool agent in `app/agents/cold_search.py` (`list_dir`, `grep`, `read_file`; 12 steps by default), then `generate_answer` answers from what it read.
4. `app/services/citation_validator.py` re-reads every cited span before the answer is returned.

`cold_search` skips steps 1–2, and `memory_only` stops after step 2. After a code change, `app/services/staleness.py` compares the evidence across two commits and marks each claim valid, stale or unknown. Then `app/onboarding/refresh.py` rebuilds the changed files and their direct callers.

## Environment and dependencies

- Python 3.11+ (tested with 3.12.14) and uv. Dependencies are locked in `backend/uv.lock`: LangGraph 1.2.16, langchain-openai 1.7.2, openai 3.35.1, FastAPI 0.146.0 and Pydantic 2.14.1.
- Node.js 20.19+ or 22.12+ (tested with 24.19.0) and pnpm for the frontend.
- `backend/.env` needs `OPENAI_API_KEY` for onboarding and answering (`LLM_MODEL` defaults to `gpt-4.1-mini`). The LLM judge also needs `GEMINI_API_KEY`. Without keys, set `QA_ENGINE=demo` to use the offline keyword demo; the test suite does not need keys.
- The reported runs used a MacBook Pro (Apple M4, 24 GB) on macOS 26.5. Latency includes network time to the OpenAI API.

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

## Reproduce the results

All commands run from `backend/`. Every result in the final report is committed, so steps 2–5 can be checked against the saved files without making any model calls.

**1. Benchmark (cost, latency, routes).** This step needs `OPENAI_API_KEY`.

```bash
uv run python -m scripts.fetch_repos
uv run python -m evals.run_memory_vs_cold --repeats 3 --max-search-steps 12 --seed 0
```

The runner asks all 48 questions with `memory_first`, `cold_search` and `memory_only`, in an order shuffled by the seed. It checks that the checkout matches the pinned commit and that the application tree is clean. Our run is `evals/results/requests-20261130-005003-561806.jsonl` with its `.summary.json`. Use `--limit 10` for a smoke run.

**2. Blind grading of repeat 1.** The judge step needs `GEMINI_API_KEY`.

```bash
RUN=evals/results/requests-20261130-005003-561806-repeat1.jsonl
# The repeat-1 file is the full run filtered to repeat 1, byte for byte:
uv run python -c "import json,sys; sys.stdout.writelines(l for l in open('evals/results/requests-20261130-005003-561806.jsonl') if json.loads(l)['repeat'] == 1)" > "$RUN"
uv run python -m evals.grade_answers prepare "$RUN" --output-dir ../grading/repeat1
uv run python -m evals.llm_judge judge ../grading/repeat1/grading-sheet.jsonl \
  --output ../grading/repeat1/judge/grading-sheet.judge.jsonl \
  --log ../grading/repeat1/judge/judge-log.jsonl
uv run python -m evals.grade_answers summarize "$RUN" \
  --sheet ../grading/repeat1/judge/grading-sheet.judge.jsonl \
  --key ../grading/repeat1/grading-key.json
```

The rubric is `evals/data/requests_rubric.json` and holds 168 criteria for the 48 questions. The reviewer sees only `grading-sheet.jsonl`, which hides strategy and route. `python -m evals.grading_spreadsheet export|import` converts a sheet to and from Excel for human graders.

**3. Judge audit.** A person grades a random sample of 30 answers without seeing the judge's grades. Agreement is then computed against the judge:

```bash
uv run python -m evals.llm_judge sample ../grading/repeat1/grading-sheet.jsonl \
  --size 30 --output-dir ../grading/repeat1/audit
uv run python -m evals.llm_judge agreement ../grading/repeat1/audit/audit.filled.jsonl \
  ../grading/repeat1/judge/grading-sheet.judge.jsonl
```

Result: `grading/repeat1/audit/agreement.json` (89.0% agreement, κ = 0.777).

**4. Staleness and refresh (Requests v2.32.5 → v2.33.0).** The checker makes no model calls; the refresh and rebuild do.

```bash
git -C data/repos/requests fetch origin tag v2.33.0
uv run python -m scripts.check_staleness requests --target v2.33.0 \
  --output evals/results/staleness/requests-v2.32.5-to-v2.33.0.json
uv run python -m evals.staleness_labels prepare \
  evals/results/staleness/requests-v2.32.5-to-v2.33.0.json --output-dir ../grading/staleness-v2.33.0
# A person fills labels.xlsx without seeing the checker's verdicts.
uv run python -m evals.staleness_labels score ../grading/staleness-v2.33.0/labels.xlsx \
  --key ../grading/staleness-v2.33.0/label-key.json
git -C data/repos/requests worktree add --detach /tmp/requests-v2.33.0 v2.33.0
uv run python -m scripts.refresh_memory requests --source-root /tmp/requests-v2.33.0 \
  --output evals/results/staleness/requests-v2.33.0-refreshed.memory.json
# Full rebuild of the same checkout, for comparison:
uv run python -c "from pathlib import Path; from app.onboarding.generate import build_memory; m = build_memory('requests', Path('/tmp/requests-v2.33.0'), exclude=('docs/*', 'setup.py')); Path('evals/results/staleness/requests-v2.33.0-full.memory.json').write_text(m.model_dump_json(indent=2))"
```

**5. Ablation.** This runs repeat 1 without claim text and is graded like step 2. Our run is `evals/results/requests-20261130-041025-268383.jsonl`, with its grades in `grading/no-claim-summaries/`.

```bash
uv run python -m evals.run_memory_vs_cold --repeats 1 --no-claim-summaries \
  --strategies memory_first memory_only
```

**6. Published summary.** `uv run python -m evals.publish` collects steps 1–4 into `data/benchmarks/requests.json`. That file is what the app's Benchmark page shows, and it includes paired bootstrap CIs (10,000 resamples, seed 0) and the SHA-256 of every source file.

Model outputs vary between runs even at temperature 0. A rerun repeats the procedure, but its numbers will only land near ours; the committed files reproduce the report's tables exactly.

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

## Verification and ownership

**Verification**

- `uv run pytest -q` runs 106 backend tests offline, with no API keys. The tests cover:
  - chunking and the call graph;
  - citation validation;
  - every QA graph route and the ordering of cold-search evidence;
  - staleness on local Git repositories (moved, edited, deleted and renamed evidence);
  - refresh, ingestion, grading, and the judge's reply parser.
- `pnpm run build` type-checks and builds the frontend.
- Each benchmark summary records the application commit, the repository snapshot, and the SHA-256 of the memory and the dataset.
- `grade_answers summarize` refuses a results file whose hash differs from the one in its grading key.
- `data/benchmarks/requests.json` lists the SHA-256 of every file that its numbers come from.
- In all 432 benchmark attempts, every returned citation was re-read from the pinned source. One `memory_only` answer whose citations could not be validated was withheld.
- Human checks: one team member graded a blind sample of 30 answers to audit the LLM judge (`grading/repeat1/audit/`). They also labeled 50 claims for the staleness study (`grading/staleness-v2.33.0/`).

**Ownership** (from the Git history)

- **Baoduo Lv**:
  - onboarding: exploration, claim generation and the Python call graph;
  - GitHub ingestion;
  - the cold-search agent;
  - the staleness checker and incremental refresh;
  - the first benchmark runner, the grading workflow and the rubric.
- **Zijie Luo**:
  - the project scaffold, API contracts and schemas;
  - the memory-first QA graph and grounded answering;
  - the evaluation fixes before the final run;
  - the spreadsheet grading, the Gemini judge and the human audit;
  - staleness labeling;
  - the final benchmark, staleness and ablation runs;
  - the published results and the app's Benchmark page.

A coding agent helped implement parts of refresh and the evaluation tooling, and reviewed the pipeline before the final run. Every change is covered by the tests above.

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
