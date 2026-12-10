import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { client, type Repository } from "@/lib/api";

export function RefreshRepository({ repo, onUpdate }: {
  repo: Repository;
  onUpdate: (repo: Repository) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const { repository_id: id, status, snapshot_id: snapshot } = repo;
  const refreshing = status === "refreshing";

  useEffect(() => {
    if (!refreshing) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const next = await client.repository(id);
        if (!active) return;
        onUpdate(next);
        setError(null);
        if (next.status === "refreshing") timer = setTimeout(poll, 1500);
        else if (!next.error) setMessage(next.snapshot_id === snapshot ? "Already up to date." : "Memory refreshed.");
      } catch (err) {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Cannot check refresh status.");
        timer = setTimeout(poll, 3000);
      }
    }
    timer = setTimeout(poll, 1500);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [id, onUpdate, refreshing, snapshot]);

  async function refresh() {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const next = await client.refreshRepository(id);
      onUpdate(next);
      if (next.status === "ready" && !next.error) {
        setMessage(next.snapshot_id === snapshot ? "Already up to date." : "Memory refreshed.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not refresh this repository.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mb-6 flex flex-wrap items-center gap-3">
      <Button type="button" variant="outline" disabled={busy || status !== "ready"} onClick={refresh}>
        <RefreshCw className={refreshing ? "size-4 animate-spin" : "size-4"}/>
        {refreshing ? "Refreshing memory…" : "Refresh from GitHub"}
      </Button>
      <div aria-live="polite" className="text-sm text-slate-400">
        {refreshing && repo.progress?.total
          ? `${repo.progress.done}/${repo.progress.total} source chunks processed`
          : refreshing ? "The current snapshot is available while the update runs." : message}
        {(error || repo.error) && <p role="alert" className="text-amber-300">{error || repo.error}</p>}
        {!refreshing && !error && !repo.error && repo.last_refresh && (
          <p>
            Since {repo.last_refresh.base_commit.slice(0, 7)} · {repo.last_refresh.stale_claims} claims flagged ·{" "}
            {repo.last_refresh.unknown_claims} could not be verified · {repo.last_refresh.rebuilt_files} files rebuilt
          </p>
        )}
        {!refreshing && !!repo.last_refresh?.dependency_changes?.length && (
          <ul className="mt-2 space-y-1">
            {repo.last_refresh.dependency_changes.map(change => <li key={change.package}>
              <span className="text-amber-300">{change.package}</span>{" "}
              {change.previous_version ?? "no exact pin"} → {change.current_version ?? "no exact pin"}
              {" · "}{change.importing_paths.length} importing files
            </li>)}
            <li>{repo.last_refresh.dependency_review_claims ?? 0} claims marked for dependency review</li>
          </ul>
        )}
      </div>
    </div>
  );
}
