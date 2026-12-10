import { ArrowLeftRight, Clock3, Coins, FileCheck2, Gauge, Info, ListChecks, RefreshCcw, Scale, UserCheck } from "lucide-react";
import type { ReactNode } from "react";
import { Card } from "@/components/ui/card";
import type { BenchmarkSummary, PairedGap, PublishedResults, StrategyResult } from "@/lib/api";

const STRATEGIES: { id: keyof PublishedResults["strategies"]; label: string }[] = [
  { id: "memory_first", label: "Memory first" },
  { id: "cold_search", label: "Cold search" },
  { id: "memory_only", label: "Memory only" },
];

const pct = (value: number | null | undefined, digits = 0) =>
  value == null ? "—" : `${(value * 100).toFixed(digits)}%`;
const num = (value: number) => Math.round(value).toLocaleString("en-US");
const secs = (value: number) => `${value.toFixed(1)}s`;
const signed = (value: number) => `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value * 100).toFixed(1)}`;

function Tile({ icon: Icon, title, value, detail }: { icon: typeof Gauge; title: string; value: string; detail: ReactNode }) {
  return <Card className="p-5">
    <Icon className="size-5 text-slate-400" aria-hidden="true"/>
    <p className="mt-4 text-sm font-medium text-slate-300">{title}</p>
    <p className="mt-2 text-2xl font-semibold tabular-nums text-slate-100 xl:text-3xl">{value}</p>
    <p className="mt-2 text-xs leading-5 text-slate-500">{detail}</p>
  </Card>;
}

function Section({ icon: Icon, title, children, note }: { icon: typeof Gauge; title: string; children: ReactNode; note?: ReactNode }) {
  return <Card className="overflow-hidden">
    <div className="flex items-center gap-2 border-b border-slate-800 px-5 py-4">
      <Icon className="size-4 text-blue-400" aria-hidden="true"/>
      <h3 className="text-sm font-semibold">{title}</h3>
    </div>
    {children}
    {note && <p className="border-t border-slate-800/70 px-5 py-3 text-xs leading-5 text-slate-500">{note}</p>}
  </Card>;
}

const ROWS: { label: string; hint: string; value: (s: StrategyResult) => string }[] = [
  { label: "Accuracy", hint: "Mean share of rubric criteria met (judge, repeat 1; abstentions score 0)", value: s => pct(s.accuracy, 1) },
  { label: "All criteria met", hint: "Answers meeting every rubric criterion", value: s => pct(s.all_criteria_met, 1) },
  { label: "Citations support answer", hint: "Among answered attempts, per the judge", value: s => pct(s.citation_support) },
  { label: "Answered", hint: "Across all repeats", value: s => `${s.answered} / ${s.attempts}` },
  { label: "Answered from memory", hint: "Share of attempts routed to memory", value: s => pct((s.routes.memory ?? 0) / s.attempts) },
  { label: "Tokens / question", hint: "Mean input + output tokens per attempt", value: s => num(s.mean_tokens) },
  { label: "Median latency", hint: "Wall-clock time per attempt", value: s => secs(s.median_latency_s) },
  { label: "p95 latency", hint: "Slowest 5% of attempts", value: s => secs(s.p95_latency_s) },
];

function GapRow({ label, gap, domain }: { label: string; gap: PairedGap; domain: [number, number] }) {
  // Both rows share one domain, so their bars are comparable.
  const [min, max] = domain;
  const x = (value: number) => `${((value - min) / (max - min)) * 100}%`;
  const [low, high] = gap.ci95;
  const summary = `${label}: memory first ${pct(gap.memory_first, 1)} vs cold search ${pct(gap.cold_search, 1)}, difference ${signed(gap.difference)} points (95% CI ${signed(low)} to ${signed(high)})`;
  return <div className="grid gap-2 px-5 py-4 sm:grid-cols-[180px_1fr_160px] sm:items-center">
    <div>
      <p className="text-sm text-slate-300">{label}</p>
      <p className="text-xs text-slate-500">{gap.questions} questions · better {gap.memory_better}, worse {gap.memory_worse}</p>
    </div>
    <div className="relative h-8" role="img" aria-label={summary} title={summary}>
      <div className="absolute inset-x-0 top-1/2 h-px bg-slate-800"/>
      <div className="absolute inset-y-1 w-px bg-slate-500" style={{ left: x(0) }}/>
      <div className="absolute top-1/2 h-2 -translate-y-1/2 rounded-full bg-blue-500/40" style={{ left: x(low), width: `calc(${x(high)} - ${x(low)})` }}/>
      <div className="absolute top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-slate-900 bg-blue-400" style={{ left: x(gap.difference) }}/>
    </div>
    <p className="text-sm tabular-nums text-slate-200 sm:text-right">{signed(gap.difference)} pts <span className="text-xs text-slate-500">[{signed(low)}, {signed(high)}]</span></p>
  </div>;
}

function Results({ r }: { r: PublishedResults }) {
  const mf = r.strategies.memory_first, cs = r.strategies.cold_search;
  const st = r.staleness;
  const outdatedValid = Object.values(st.valid_claims_outdated).reduce((a, b) => a + b, 0);
  const labeledValid = Object.values(st.valid_claims_labeled).reduce((a, b) => a + b, 0);
  const savedTokens = 1 - st.incremental_refresh.tokens / st.full_rebuild.tokens;
  const gaps = [r.accuracy_gap.all_questions, r.accuracy_gap.memory_hits];
  const gapDomain: [number, number] = [
    Math.min(0, ...gaps.map(g => g.ci95[0])) - 0.03,
    Math.max(0, ...gaps.map(g => g.ci95[1])) + 0.03,
  ];
  return <>
    <div className="grid gap-4 sm:grid-cols-3">
      <Tile icon={ListChecks} title="Accuracy (memory first vs cold)" value={`${pct(mf.accuracy, 1)} vs ${pct(cs.accuracy, 1)}`}
        detail={<>Paired gap {signed(r.accuracy_gap.all_questions.difference)} pts; {signed(r.accuracy_gap.memory_hits.difference)} pts on memory hits.</>}/>
      <Tile icon={Coins} title="Tokens per question" value={`${num(mf.mean_tokens)} vs ${num(cs.mean_tokens)}`}
        detail={<>{pct(1 - mf.mean_tokens / cs.mean_tokens)} fewer. Memory build ({num(r.memory_build.tokens)} tokens) pays back after {r.memory_build.break_even_questions.toFixed(1)} questions.</>}/>
      <Tile icon={Clock3} title="Median latency" value={`${secs(mf.median_latency_s)} vs ${secs(cs.median_latency_s)}`}
        detail={<>p95 is close: {secs(mf.p95_latency_s)} vs {secs(cs.p95_latency_s)}, since memory misses fall back to search.</>}/>
    </div>

    <Section icon={ArrowLeftRight} title="Strategy comparison"
      note={<>{r.questions} SWE-QA questions on {r.repository}@{r.snapshot_id.slice(0, 12)}, {r.repeats} repeats, answers by {r.answer_model}. Accuracy is graded by {r.judge_model} on repeat 1; cold search hit its {r.max_search_steps}-step budget in {cs.search_budget_exhausted} of {cs.attempts} attempts.</>}>
      <div className="overflow-x-auto"><table className="w-full text-left text-sm">
        <thead><tr className="border-b border-slate-800 text-xs text-slate-500">
          <th scope="col" className="px-5 py-3 font-medium">Metric</th>
          {STRATEGIES.map(s => <th key={s.id} scope="col" className="px-5 py-3 text-right font-medium">{s.label}</th>)}
        </tr></thead>
        <tbody>{ROWS.map(row => <tr key={row.label} className="border-b border-slate-800/60 last:border-0">
          <th scope="row" className="px-5 py-3 font-normal text-slate-300" title={row.hint}>{row.label}</th>
          {STRATEGIES.map(s => <td key={s.id} className="px-5 py-3 text-right tabular-nums text-slate-200">{row.value(r.strategies[s.id])}</td>)}
        </tr>)}</tbody>
      </table></div>
    </Section>

    <Section icon={Scale} title="Accuracy gap: memory first minus cold search (percentage points)"
      note="Same questions, paired; bars are 95% bootstrap intervals, the vertical line is no difference. Left of it, cold search is more accurate.">
      <div className="divide-y divide-slate-800/60">
        <GapRow label="All questions" gap={r.accuracy_gap.all_questions} domain={gapDomain}/>
        <GapRow label="Memory hits only" gap={r.accuracy_gap.memory_hits} domain={gapDomain}/>
      </div>
    </Section>

    <div className="grid gap-4 lg:grid-cols-2">
      <Section icon={UserCheck} title="Judge validated against humans"
        note={`A person graded ${r.judge_validation.answers} answers blind; agreement is per rubric criterion.`}>
        <dl className="grid grid-cols-2 gap-4 p-5 text-sm">
          <div><dt className="text-xs text-slate-500">Criteria agreement</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{pct(r.judge_validation.criteria_agreement)}</dd></div>
          <div><dt className="text-xs text-slate-500">Cohen's κ</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{r.judge_validation.criteria_kappa.toFixed(2)}</dd></div>
          <div><dt className="text-xs text-slate-500">Citation support agreement</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{pct(r.judge_validation.citation_support_agreement)}</dd></div>
          <div><dt className="text-xs text-slate-500">Judge minus human score</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{signed(r.judge_validation.judge_minus_human_score)} pts</dd></div>
        </dl>
      </Section>

      <Section icon={RefreshCcw} title={`Staleness: ${st.base.slice(0, 7)} → ${st.target.slice(0, 7)}`}
        note={`${st.labeled_claims} claims labeled blind. Claims already wrong before the update count as memory errors, not staleness.`}>
        <dl className="grid grid-cols-2 gap-4 p-5 text-sm">
          <div><dt className="text-xs text-slate-500">Flagged stale</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{st.claims.stale} / {st.claims.valid + st.claims.stale + st.claims.unknown}</dd></div>
          <div><dt className="text-xs text-slate-500">Stale flags that were real</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{pct(st.stale_precision)}</dd></div>
          <div><dt className="text-xs text-slate-500">Missed in valid sample</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{outdatedValid} / {labeledValid}</dd></div>
          <div><dt className="text-xs text-slate-500">Wrong before the update</dt><dd className="mt-1 text-2xl font-semibold tabular-nums">{pct(st.memory_error_rate)}</dd></div>
          <div className="col-span-2 rounded-xl border border-slate-800 bg-slate-950/40 p-3 text-xs leading-5 text-slate-400">
            Incremental refresh: {st.incremental_refresh.llm_calls} calls, {num(st.incremental_refresh.tokens)} tokens. Full rebuild: {st.full_rebuild.llm_calls} calls, {num(st.full_rebuild.tokens)} tokens ({pct(savedTokens)} saved; whole changed files are rebuilt).
          </div>
        </dl>
      </Section>
    </div>

    <details className="rounded-2xl border border-slate-800 bg-slate-900/40 px-5 py-3 text-xs text-slate-500">
      <summary className="flex cursor-pointer items-center gap-2 text-slate-400"><FileCheck2 className="size-4" aria-hidden="true"/>Sources ({Object.keys(r.sources).length} committed files, published {r.published_on})</summary>
      <ul className="mt-3 space-y-1 font-mono">{Object.entries(r.sources).map(([name, s]) =>
        <li key={name} className="break-all"><span className="text-slate-400">{s.path}</span> <span className="text-slate-600">sha256 {s.sha256.slice(0, 12)}</span></li>)}</ul>
    </details>
  </>;
}

export function BenchmarkView({ summary }: { summary: BenchmarkSummary | null }) {
  return <div className="space-y-5 animate-enter">
    <Card className="border-blue-900/30 bg-blue-950/10 p-5">
      <div className="flex gap-3"><Info className="mt-1 size-5 shrink-0 text-blue-300" aria-hidden="true"/><div>
        <h2 className="font-semibold">Benchmark results</h2>
        <p className="mt-1 text-sm leading-6 text-slate-400">Memory first, cold search and memory only on the same questions: cost, speed and graded accuracy, plus how the memory holds up across a release.</p>
      </div></div>
    </Card>
    {summary?.available && summary.results ? <Results r={summary.results}/> :
      <Card className="p-5 text-sm text-slate-400">{summary?.message ?? "Connect to FastAPI to load benchmark results."}</Card>}
    {summary?.available && <div className="flex items-center gap-2 text-xs text-slate-500"><Gauge className="size-4" aria-hidden="true"/><span>{summary.message}</span></div>}
  </div>;
}
