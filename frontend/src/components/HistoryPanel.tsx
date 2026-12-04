import { Clock3, History, RefreshCw } from 'lucide-react';
import type { HistoryEntry } from '../services/opsApi';
import { formatBstTimestamp } from './format';
import { StatusBadge } from './StatusBadge';

interface HistoryPanelProps {
  entries: HistoryEntry[];
  loading: boolean;
  error: string | null;
  onSelect: (entry: HistoryEntry) => void;
  onRefresh: () => void;
}

export function HistoryPanel({ entries, loading, error, onSelect, onRefresh }: HistoryPanelProps) {
  return (
    <section className="panel overflow-hidden" aria-labelledby="history-title">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 px-5 py-4 sm:px-6">
        <div className="flex items-center gap-2.5">
          <History aria-hidden="true" className="h-4 w-4 text-slate-500" />
          <div>
            <h2 id="history-title" className="text-sm font-semibold text-slate-200">Recent analysis runs</h2>
            <p className="mt-0.5 text-[0.68rem] text-slate-500">Select a run to inspect its evidence and verdict.</p>
          </div>
        </div>
        <button type="button" onClick={onRefresh} disabled={loading} className="icon-button" aria-label="Refresh analysis history" title="Refresh history">
          <RefreshCw aria-hidden="true" className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
        </button>
      </div>

      <div className="p-3 sm:p-4">
        {error && (
          <div className="m-1 rounded-xl border border-amber-400/20 bg-amber-400/[0.05] px-4 py-3 text-xs leading-5 text-amber-200" role="status">
            History could not be refreshed: {error}
          </div>
        )}

        {loading && entries.length === 0 ? (
          <div className="grid gap-2 md:grid-cols-2" aria-label="Loading analysis history">
            {[0, 1, 2].map((item) => <div key={item} className="skeleton h-20 rounded-xl" />)}
          </div>
        ) : entries.length > 0 ? (
          <div className="grid gap-2 md:grid-cols-2">
            {entries.slice(0, 8).map((entry, index) => (
              <button
                key={`${entry.scenario_id}-${entry.run_at}-${index}`}
                type="button"
                onClick={() => onSelect(entry)}
                className="group flex items-center gap-3 rounded-xl border border-transparent bg-ink-950/30 p-3.5 text-left transition hover:border-slate-700 hover:bg-slate-800/35"
              >
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-slate-700/70 bg-slate-800/50 font-mono text-xs font-bold text-slate-300 transition group-hover:border-emerald-400/25 group-hover:text-emerald-300">
                  {entry.scenario_id}
                </span>
                <span className="min-w-0 flex-1">
                  <StatusBadge status={entry.status} />
                  <span className="mt-1.5 flex items-center gap-1.5 text-[0.65rem] text-slate-500">
                    <Clock3 aria-hidden="true" className="h-3 w-3 shrink-0" />
                    <time dateTime={entry.run_at} className="truncate">{formatBstTimestamp(entry.run_at)}</time>
                  </span>
                </span>
                <span className="text-xs text-slate-600 transition group-hover:translate-x-0.5 group-hover:text-slate-300" aria-hidden="true">→</span>
              </button>
            ))}
          </div>
        ) : !error ? (
          <div className="flex flex-col items-center px-4 py-8 text-center">
            <Clock3 aria-hidden="true" className="h-5 w-5 text-slate-600" />
            <p className="mt-2 text-xs font-medium text-slate-400">No analysis runs yet</p>
            <p className="mt-1 text-[0.68rem] text-slate-600">Completed scenario runs will appear here for review.</p>
          </div>
        ) : null}
      </div>
    </section>
  );
}
