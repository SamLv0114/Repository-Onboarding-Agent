type PublishedStrategy = "memory_first" | "cold_search" | "memory_only";
export type Strategy = PublishedStrategy | "targeted_memory_first";
export type RouteUsed = "memory" | "live_search" | "cold_search" | "no_evidence" | "targeted_search";

export type RepositoryStatus = "ready" | "not_onboarded" | "queued" | "cloning" | "onboarding" | "refreshing" | "failed";
export interface DependencyReview {
  package: string;
  previous_version: string | null;
  current_version: string | null;
  importing_paths: string[];
  affected_paths: string[];
}
export interface Repository {
  repository_id: string;
  name: string;
  url?: string | null;
  snapshot_id: string;
  source_available: boolean;
  memory_available: boolean;
  status: RepositoryStatus;
  progress?: { done: number; total: number } | null;
  error?: string | null;
  can_refresh: boolean;
  last_refresh?: {
    base_commit: string;
    valid_claims: number;
    stale_claims: number;
    unknown_claims: number;
    rebuilt_files: number;
    dependency_changes?: DependencyReview[];
    dependency_review_claims?: number;
  } | null;
}
export interface EvidencePointer { path: string; start_line: number; end_line: number; content_hash?: string }
export interface ArchitectureClaim {
  claim_id: string;
  title: string;
  text: string;
  keywords: string[];
  level: "repository" | "file";
  status: "valid" | "stale" | "unknown";
  evidence: EvidencePointer[];
}
export interface LLMUsage { llm_calls: number; input_tokens: number; output_tokens: number }
export interface BuildCost extends LLMUsage { model: string; elapsed_s: number }
export interface QAUsage extends LLMUsage { tool_calls: number }
export interface ArchitectureMemory {
  repository_id: string;
  snapshot_id: string;
  build_cost?: BuildCost | null;
  claims: ArchitectureClaim[];
  dependency_reviews?: DependencyReview[];
}
export interface Citation extends EvidencePointer { preview: string }
export interface QAResponse {
  repository_id: string;
  question: string;
  answer: string;
  strategy_used: RouteUsed;
  citations: Citation[];
  matched_claim_ids: string[];
  is_demo: boolean;
  elapsed_ms: number;
  answer_status?: "answered" | "insufficient_evidence" | "invalid_citations" | "generation_error" | null;
  usage?: QAUsage | null;
  note?: string | null;
  covered_parts?: string[];
  missing_parts?: string[];
}
export interface StrategyResult {
  attempts: number;
  answered: number;
  routes: Partial<Record<RouteUsed, number>>;
  mean_tokens: number;
  median_latency_s: number;
  p95_latency_s: number;
  search_budget_exhausted: number;
  accuracy: number;
  all_criteria_met: number;
  citation_support: number | null;
  graded_attempts: number;
}
export interface PairedGap {
  questions: number;
  memory_first: number;
  cold_search: number;
  difference: number;
  ci95: [number, number];
  memory_better: number;
  memory_worse: number;
}
export interface RebuildCost { llm_calls: number; tokens: number; elapsed_s: number }
export interface PublishedResults {
  repository: string;
  snapshot_id: string;
  application_commit: string;
  answer_model: string;
  judge_model: string;
  questions: number;
  repeats: number;
  max_search_steps: number;
  published_on: string;
  strategies: Record<PublishedStrategy, StrategyResult>;
  memory_build: {
    tokens: number;
    llm_calls: number;
    elapsed_s: number;
    tokens_saved_per_question: number;
    break_even_questions: number;
  };
  accuracy_gap: { all_questions: PairedGap; memory_hits: PairedGap };
  judge_validation: {
    answers: number;
    criteria: number;
    criteria_agreement: number;
    criteria_kappa: number;
    citation_support_agreement: number;
    judge_minus_human_score: number;
  };
  staleness: {
    base: string;
    target: string;
    claims: { valid: number; stale: number; unknown: number };
    labeled_claims: number;
    stale_precision: number;
    valid_claims_outdated: Record<string, number>;
    valid_claims_labeled: Record<string, number>;
    memory_error_rate: number | null;
    incremental_refresh: RebuildCost;
    full_rebuild: RebuildCost;
  };
  sources: Record<string, { path: string; sha256: string }>;
}
export interface BenchmarkSummary { available: boolean; message: string; results: PublishedResults | null }

const API_ROOT = import.meta.env.VITE_API_BASE_URL || "/api";

async function api<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_ROOT}${path}`, options);
  } catch {
    throw new Error("Cannot reach FastAPI. Start the backend on http://localhost:8000.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null) as {detail?: string} | null;
    throw new Error(body?.detail || `API request failed (${response.status})`);
  }
  return await response.json() as T;
}

export const client = {
  health: () => api<{status: string}>("/health"),
  repositories: () => api<Repository[]>("/repositories"),
  repository: (id: string) => api<Repository>(`/repositories/${encodeURIComponent(id)}`),
  refreshRepository: (id: string) => api<Repository>(`/repositories/${encodeURIComponent(id)}/refresh`, {
    method: "POST",
  }),
  addRepository: (url: string) => api<Repository>("/repositories", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url }),
  }),
  memory: (id: string) => api<ArchitectureMemory>(`/repositories/${encodeURIComponent(id)}/memory`),
  benchmarks: () => api<BenchmarkSummary>("/benchmarks/summary"),
  ask: (question: string, strategy: Strategy, repository_id: string) => api<QAResponse>("/qa/ask", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, strategy, repository_id }),
  }),
};
