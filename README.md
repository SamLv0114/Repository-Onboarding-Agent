# Repository Onboarding Agent — AMS 691

A research prototype that learns a repository once and answers questions using stored architecture claims and cited source lines.

- **Backend:** FastAPI + Pydantic + LangGraph (onboarding, versioned memory refresh, and repository QA)
- **Frontend:** React + TypeScript + Vite + Tailwind CSS v4 + shadcn/ui-style local components
- **Shared:** Architecture Memory JSON Schema and API contracts
- **Evaluation:** Pinned SWE-QA questions, reproducible run metadata, and blinded checklist grading.

The original benchmark compares three strategies on 48 SWE-QA questions for Requests v2.32.5 (432 attempts) and checks memory after the v2.33.0 release. The first repeat was graded. The app's **Benchmark** page shows those results. The December follow-up adds Targeted Search and dependency review, with its own results and reproduction steps below.

## Repository & frozen version

- **Repository** — [SamLv0114/Repository-Onboarding-Agent](https://github.com/SamLv0114/Repository-Onboarding-Agent).
- **Original benchmark snapshot** — `bb6c4ed` (merge of PR #6). The November 30, 2026 benchmark summary separately records application commit `54ffe68a229d4530a9f0a7f9e4a9c03751fdc0fc` and a clean tree. The frozen report checkout and the recorded benchmark commit are different. The saved files are the source of truth for the report's numbers.
- **December 10, 2026 follow-up** — `ams691-final` is the frozen submission tag. Both live comparison runs record base commit `75ccbf63eb8c9a8fd695c5272bc63e551181b096` and `application_dirty: true` because they used local development code. The initial run predates the coverage reviewer. The submission contains the reviewed implementation and both saved runs.
- **Evaluated source** — `psf/requests` v2.32.5, commit `b25c87d7cb8d6a18a37fa12442b5f883f9e41741`, pinned in [`backend/data/repos.json`](backend/data/repos.json). The report's staleness study targets v2.33.0, commit `bc04dfd6dad4cb02cd92f5daa81eb562d280a761`.

## Architecture & execution path

The React app sends `/api` requests to FastAPI. `POST /api/repositories` starts a background import and returns a job status. `POST /api/qa/ask` runs the QA graph below. The frontend keeps polling imports until the source and memory are ready.

Onboarding runs once per repository snapshot:

1. `app/onboarding/explore.py` lists source files and reads the README and recent history. It splits long files into chunks of at most 400 lines, preferring a definition boundary where it finds one.
2. `app/onboarding/generate.py` makes one model call per chunk to propose claims. It checks that cited ranges exist inside the chunk and stores a SHA-256 of each excerpt. A final model call writes repository-level claims, with context from a static Python AST call graph. The frozen Requests memory predates the call graph.
3. The app stores claims and build cost together as local JSON. The pinned benchmark memory is under `backend/data/memory/`. Repositories added through the app and their memory live under `backend/data/runtime/`.

Each question follows the LangGraph in `app/agents/qa_graph.py`:

1. `retrieve_memory` ranks claims (`app/services/retrieval.py`) and re-reads their evidence, dropping any claim whose hash no longer matches.
2. `answer_from_memory` makes one model call (`app/services/answering.py`) that either answers with cited evidence IDs or declines.
3. On a decline, `search` runs the tool agent in `app/agents/cold_search.py` (`list_dir`, `grep`, `read_file`; 12 steps by default), then `generate_answer` answers from what it read.
4. `app/services/citation_validator.py` re-reads every cited span before the answer is returned.

`memory_first` follows all four steps as needed. `cold_search` starts at step 3, and `memory_only` abstains if step 2 cannot answer. `targeted_memory_first` uses [`app/services/coverage.py`](backend/app/services/coverage.py) to identify missing parts before deciding what to search. After a code change, `app/services/staleness.py` compares two commits and marks each claim valid, stale, or unknown. `app/onboarding/refresh.py` rebuilds affected files and files containing direct Python callers it can resolve.

## Environment & dependencies

- Git, Python 3.11 or later, and uv. [`backend/uv.lock`](backend/uv.lock) pins LangGraph 1.2.16, langchain-openai 1.7.2, openai 3.35.1, FastAPI 0.146.0, and Pydantic 2.14.1.
- A supported Node.js release (20.19+, 22.12+, or newer LTS) and pnpm for the frontend. The frontend lockfile is [`frontend/pnpm-lock.yaml`](frontend/pnpm-lock.yaml).
- Set `OPENAI_API_KEY` in `backend/.env` for live onboarding, answering, or benchmark runs. `LLM_MODEL` defaults to `gpt-4.1-mini`. Set `GEMINI_API_KEY` only if rerunning the Gemini judge. The offline reproduction, dependency demo, and tests use no model keys after dependencies are installed. Set `QA_ENGINE=demo` for the separate offline keyword QA fixture.
- The team reported a MacBook Pro (Apple M4, 24 GB), macOS 26.5, Python 3.12.14, and Node.js 24.19.0 for the original project runs. These are reference details, not hardware requirements. Live timings include API and network time, which can vary between runs.

### Install the tools and get the code

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and [pnpm](https://pnpm.io/installation) if they are missing. Clone the repository and check out the report tag.

```bash
git clone --branch ams691-final https://github.com/SamLv0114/Repository-Onboarding-Agent.git
cd Repository-Onboarding-Agent
```

### Run the backend

```bash
cd backend
uv sync --locked
uv run uvicorn app.main:app --reload --reload-dir app --port 8000
```

`--reload-dir app` matters: repositories added from a link are cloned under `backend/data/`, and a plain `--reload` would restart the server (and kill the onboarding job) as soon as the clone writes `.py` files.

Local endpoints are [API docs](http://localhost:8000/docs) and [health](http://localhost:8000/api/health).

### Run the frontend in a second terminal

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm run dev
```

Open [the app](http://localhost:5173). The Vite dev proxy forwards `/api` calls to the backend on port 8000.

## Evaluation repository and memory

Evaluation repositories are pinned in `backend/data/repos.json`. The first is **requests v2.32.5**, the commit whose line numbers match the SWE-QA `requests` questions.

```bash
cd backend
uv run python -m scripts.fetch_repos          # clone into data/repos/ and check out the pinned commit
```

The pinned memory is already committed. To regenerate it for a separate experiment, run `uv run python -m scripts.onboard requests --output /tmp/requests-rebuilt.json`. Use `--max-files 3` for a trial. Onboarding makes one model call per source chunk and one repository-level call, which receives statically resolved Python call sites. Evidence ranges are checked and fingerprinted. The token counts and elapsed build time are stored in `build_cost`.

## Learn a public GitHub repository

In the web app, paste a link like `https://github.com/owner/repo` into **Learn a repository**. The backend clones it into `backend/data/runtime/` (gitignored), onboards it in the background, and shows progress. When it's ready, it's selected automatically and you can ask questions. The same thing is available through the API as `POST /api/repositories {"url": ...}`; poll `GET /api/repositories/{id}` for `status` and `progress`.

- Only public `https://github.com/owner/repo` links are accepted. Cloning runs no repository code: no hooks, no submodules, no LFS, and symlinks are checked out as plain files.
- Python and JS/TS files are onboarded. `docs/`, `node_modules/`, `dist/`, `build/`, `vendor/`, minified files, and files over 300 KB are skipped.
- Repositories with more than 60,000 lines of supported source are refused to limit onboarding cost. The `MAX_ONBOARD_LINES` environment variable controls this limit.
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

## Targeted search and dependency review

Choose **Targeted search** in the web app, or send `strategy: "targeted_memory_first"` to the QA endpoint. The first model call identifies which parts of the question are supported by verified memory. When it proposes a complete answer, a separate model call checks the draft against the original question and only the excerpts the draft cites. If coverage is partial, the graph keeps supported spans and searches the remaining subquestions in one session. Without usable seed evidence it searches the original question. The final answer cites the available evidence and identifies material gaps. `covered_parts` and `missing_parts` describe the state before search. The additional review is a model check, so it can still miss mistakes.

During refresh, RepoLens compares standalone exact pins in the root `requirements.txt` across the two commits. Static imports associate a package with likely source files. The report records both the pin change and the claims needing dependency review, including claims whose own source spans still match. This prototype handles recognizable direct Python pins and import names. Version ranges, requirement includes, lockfiles, runtime environment changes, and dynamic imports are outside that detection scope.

To supply version-specific evidence, commit a Markdown excerpt at `dependency-evidence/<normalized-package>/<exact-pin>.md`. Include its upstream provenance in the excerpt for a real repository. Targeted QA verifies the excerpt against the active commit, and a claim about changed package behavior must cite the matching version excerpt. If that evidence is absent, the answer reports what it could not verify. These excerpts are supplied by the repository and are not fetched or authenticated against an upstream package registry by RepoLens.

The offline demo creates two temporary Git snapshots with a pin-only change. It exercises real refresh, routing, and citation validation with deterministic model fixtures. In one case the answer cites documentation for the new pin. In the other it answers the application part and leaves the dependency behavior unverified. It does not install the simulated dependency or measure performance on third-party packages.

```bash
cd backend
uv run python -m scripts.demo_dependency_refresh
```

## Reproduction procedure

Run the commands below from `backend/` after `uv sync --locked`. The saved artifacts reproduce the reported numbers without model calls. A live rerun uses the configured models and can produce different answers, latency, and scores.

### December Targeted Search follow-up

The [follow-up manifest](backend/evals/results/targeted/final/manifest.json) identifies the saved runs, judge inputs and outputs, and their hashes. The [initial run](backend/evals/results/targeted/final/initial/summary.json) predates the separate coverage reviewer. The [reviewed run](backend/evals/results/targeted/final/reviewed/summary.json) used that check and reused 35 completed attempts from its own checkpoint. Both ran on December 10 with the pinned Requests checkout and memory, `gpt-4.1-mini`, seed 0, and a 12-step search budget. Each has 144 attempts (48 questions × three repeats), with only the first repeat graded. The two follow-up runs and the November baseline were collected separately, so comparisons describe these runs. “Reviewed” refers to the QA coverage check. Both runs also use the grading judge to measure answer quality.

The initial and reviewed first repeats scored 39.4% and 45.6% on the answer checklist. Across all attempts, mean tokens rose from 11,265 to 13,438 and median latency from 5.19 to 12.63 seconds. The paired confidence interval on the score difference includes zero. Use the command below to verify the saved files and recompute these results without calling a model.

```bash
uv run python -m evals.reproduce_targeted
```

The helper reproduces the initial results from the saved artifacts, since the current application uses the reviewer for proposed complete memory answers. Use `uv run python -m evals.reproduce_targeted --repeat1 reviewed` (or `initial`) to print the exact first-repeat JSONL used for grading.

To set up a fresh live run of the reviewed strategy, fetch the benchmark source once and verify the plan before making model calls.

```bash
uv run python -m scripts.fetch_repos
uv run python -m evals.run_memory_vs_cold --strategies targeted_memory_first \
  --repeats 3 --max-search-steps 12 --seed 0 --plan-only
```

Remove `--plan-only`, set `OPENAI_API_KEY`, and add `--output-dir /tmp/repolens-targeted` to run the 144 attempts. To run a new head-to-head comparison, use `--strategies cold_search memory_first targeted_memory_first` with the same flags for 432 attempts. The runner records checkout and input hashes, model, settings, and application worktree status. When multiple strategies are scheduled, the summary pairs token and latency measurements by question and repeat.

The runner flushes each attempt to its JSONL as a checkpoint. To resume an interrupted run, keep its `.run.json` sidecar beside the checkpoint, then repeat the original command with the same application code, model, repository, question selection, strategies, repeats, and search budget. Add `--resume-from` with the old JSONL path.

```bash
uv run python -m evals.run_memory_vs_cold --strategies targeted_memory_first \
  --repeats 3 --max-search-steps 12 --seed 0 --output-dir /tmp/repolens-targeted \
  --resume-from /tmp/repolens-targeted/requests-YYYYMMDD-HHMMSS-ffffff.jsonl
```

Use your actual checkpoint filename. Add `--plan-only` to see how many attempts can be reused before spending quota. The resumed run writes a new file, reuses completed outcomes including abstentions, and retries failed or missing attempts. For new quality scores, filter the JSONL to repeat 1 and follow the blinded grading steps below with a fresh output directory.

### November final report

The [published summary](backend/data/benchmarks/requests.json) links to the frozen inputs and their SHA-256 hashes. This command recomputes the numbers from those files without a model call. The regenerated JSON uses today's publication date. The live procedures below rerun the experiments.

```bash
uv run python -m evals.publish --output /tmp/repolens-report-benchmark.json
```

**1. Benchmark (cost, latency, routes).** This step needs `OPENAI_API_KEY`.

```bash
uv run python -m scripts.fetch_repos
uv run python -m evals.run_memory_vs_cold --repeats 3 --max-search-steps 12 --seed 0 \
  --output-dir /tmp/repolens-original-protocol
```

The runner asks all 48 questions with `memory_first`, `cold_search`, and `memory_only`, with strategy order determined by the seed. It requires a clean Requests checkout at the pinned commit and records whether the application worktree is dirty. The [saved run](backend/evals/results/requests-20261130-005003-561806.jsonl) and its [summary](backend/evals/results/requests-20261130-005003-561806.summary.json) give the original results. Use `--limit 10` for a shorter live run.

**2. Blind grading of repeat 1.** The saved grades can be summarized offline. To produce new grades, prepare a fresh grading packet from repeat 1 and run the judge with `GEMINI_API_KEY`.

```bash
RUN=evals/results/requests-20261130-005003-561806-repeat1.jsonl
uv run python -m evals.grade_answers summarize "$RUN" \
  --sheet ../grading/repeat1/judge/grading-sheet.judge.jsonl \
  --key ../grading/repeat1/grading-key.json
```

For a new run, replace `new-run.jsonl` with its path:

```bash
uv run python -c 'import json, sys; print("".join(line for line in open(sys.argv[1]) if json.loads(line)["repeat"] == 1), end="")' \
  new-run.jsonl > /tmp/repolens-repeat1.jsonl
uv run python -m evals.grade_answers prepare /tmp/repolens-repeat1.jsonl \
  --output-dir /tmp/repolens-grading
uv run python -m evals.llm_judge judge /tmp/repolens-grading/grading-sheet.jsonl \
  --output /tmp/repolens-grading/grades.jsonl --log /tmp/repolens-grading/judge-log.jsonl
uv run python -m evals.grade_answers summarize /tmp/repolens-repeat1.jsonl \
  --sheet /tmp/repolens-grading/grades.jsonl --key /tmp/repolens-grading/grading-key.json
```

The rubric is `evals/data/requests_rubric.json` and holds 168 criteria for the 48 questions. The reviewer sees only `grading-sheet.jsonl`, which hides strategy and route. `python -m evals.grading_spreadsheet export|import` converts a sheet to and from Excel for human graders.

**3. Judge audit.** A person grades a random sample of 30 answers without seeing the judge's grades. Agreement is then computed against the judge:

```bash
uv run python -m evals.llm_judge agreement ../grading/repeat1/audit/audit.filled.jsonl \
  ../grading/repeat1/judge/grading-sheet.judge.jsonl
```

The [saved audit](grading/repeat1/audit/agreement.json) reports 89.0% agreement and κ = 0.777. To draw a fresh blind sample, run `uv run python -m evals.llm_judge sample ../grading/repeat1/grading-sheet.jsonl --size 30 --output-dir /tmp/repolens-audit` and fill it in before computing agreement.

**4. Staleness and refresh (Requests v2.32.5 → v2.33.0).** The checker and scoring make no model calls. To reproduce the [published claim scoring](grading/staleness-v2.33.0/score.json), use the completed workbook and the five sample IDs identified as already wrong on v2.32.5:

```bash
uv run python -m evals.staleness_labels score ../grading/staleness-v2.33.0/labels.xlsx \
  --key ../grading/staleness-v2.33.0/label-key.json --already-wrong L009,L049,L050,L025,L026
```

To regenerate the evidence report and prepare a new blind workbook:

```bash
git -C data/repos/requests fetch origin tag v2.33.0
uv run python -m scripts.check_staleness requests --target v2.33.0 \
  --output /tmp/repolens-staleness-report.json
uv run python -m evals.staleness_labels prepare \
  /tmp/repolens-staleness-report.json --output-dir /tmp/repolens-staleness-labels
```

To repeat the cost comparison, both of the following builds use `OPENAI_API_KEY`. Use a new worktree path if you have already run the refresh example above.

```bash
git -C data/repos/requests worktree add --detach /tmp/requests-v2.33.0 v2.33.0
uv run python -m scripts.refresh_memory requests --source-root /tmp/requests-v2.33.0 \
  --output /tmp/requests-v2.33.0-refreshed.memory.json
uv run python -c "from pathlib import Path; from app.onboarding.generate import build_memory; from app.services.repositories import get_repository; memory = build_memory('requests', Path('/tmp/requests-v2.33.0'), exclude=get_repository('requests').exclude); Path('/tmp/requests-v2.33.0-full.memory.json').write_text(memory.model_dump_json(indent=2))"
```

**5. Ablation.** This runs repeat 1 without claim text and is graded like step 2. Our run is `evals/results/requests-20261130-041025-268383.jsonl`, with its grades in `grading/no-claim-summaries/`.

```bash
uv run python -m evals.run_memory_vs_cold --repeats 1 --no-claim-summaries \
  --strategies memory_first memory_only --output-dir /tmp/repolens-ablation
```

The published summary includes paired bootstrap confidence intervals (10,000 resamples, seed 0). New live results are a separate experiment. Keep the frozen artifacts intact when testing a rerun.

## Verification & ownership

### Verification

```bash
cd backend
uv run pytest -q
```

And to verify frontend types/build after dependencies are installed:

```bash
cd frontend
pnpm run build
```

- `uv run pytest -q` runs 125 backend tests offline, with no API keys. The tests cover:
  - chunking and the call graph;
  - citation validation;
  - every QA graph route and the ordering of cold-search evidence;
  - staleness on local Git repositories (moved, edited, deleted and renamed evidence);
  - refresh, ingestion, grading, and the judge's reply parser;
  - coverage review, targeted fallback, dependency pin changes, and checkpoint resume.
- `pnpm run build` type-checks and builds the frontend.
- Benchmark summaries record the application commit and worktree status, repository snapshot, and SHA-256 of the memory and dataset. The follow-up manifest records the saved file hashes and distinguishes the two December runs from the November report.
- `grade_answers summarize` refuses a results file whose hash differs from the one in its grading key.
- `data/benchmarks/requests.json` lists the SHA-256 of every file that its numbers come from.
- In all 432 benchmark attempts, every returned citation was re-read from the pinned source. One `memory_only` answer whose citations could not be validated was withheld.
- Human checks: one team member graded a blind sample of 30 answers to audit the LLM judge (`grading/repeat1/audit/`). They also labeled 50 claims for the staleness study (`grading/staleness-v2.33.0/`).

### Group member contributions

The roles below follow the Git history.

- **Baoduo Lv**:
  - onboarding: exploration, claim generation and the Python call graph;
  - GitHub ingestion;
  - the cold-search agent;
  - the staleness checker and incremental refresh;
  - the first benchmark runner, the grading workflow and the rubric;
  - led the December follow-up and ran the Targeted Search answer and grading experiments.
- **Zijie Luo**:
  - the project scaffold, API contracts and schemas;
  - the memory-first QA graph and grounded answering;
  - the evaluation fixes before the final run;
  - the spreadsheet grading, the Gemini judge and the human audit;
  - staleness labeling;
  - the final benchmark, staleness and ablation runs;
  - the published results and the app's Benchmark page.

A coding agent helped implement parts of refresh and evaluation tooling, and reviewed the pipeline before the original final run. A coding agent also assisted with the December implementation, tests, and reproduction tooling.

## Current API

- `GET /api/health` — simple health check
- `GET /api/repositories` — list available repositories and their job status
- `GET /api/repositories/{repository_id}/memory` — display architecture memory
- `POST /api/repositories` — learn a GitHub repository from its link (runs in the background)
- `GET /api/repositories/{repository_id}` — current snapshot, status, and progress
- `POST /api/repositories/{repository_id}/refresh` — start an incremental refresh for a repository added by link
- `GET /api/repositories/{repository_id}/staleness` — claim-level evidence report for the last successful refresh
- `POST /api/qa/ask` — `memory_first`, `cold_search`, `memory_only`, or `targeted_memory_first`; returns route, validated citations, answer status, and usage. `max_search_steps` controls the budget for both cold search and fallback.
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
