import type { HistoryEntry } from '../services/opsApi';
import { formatBstTimestamp } from './format';
import { getStatusLabel } from './StatusBadge';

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
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 px-4 py-3 sm:px-5">
        <div>
          <h2 id="history-title" className="text-sm font-semibold text-slate-200">Recent analysis runs</h2>
          <p className="mt-0.5 text-[0.68rem] text-slate-500">Select a run to inspect its evidence and verdict.</p>
        </div>
        <button type="button" onClick={onRefresh} disabled={loading} className="text-xs font-medium text-slate-500 transition hover:text-slate-200 disabled:cursor-not-allowed disabled:opacity-50">
          {loading ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      <div className="p-3 sm:p-3.5">
        {error && (
          <div className="m-1 rounded-xl border border-amber-400/20 bg-amber-400/[0.05] px-4 py-3 text-xs leading-5 text-amber-200" role="status">
            History could not be refreshed: {error}
          </div>
        )}

        {loading && entries.length === 0 ? (
          <div className="grid gap-2" aria-label="Loading analysis history">
            {[0, 1, 2].map((item) => <div key={item} className="skeleton h-20 rounded-xl" />)}
          </div>
        ) : entries.length > 0 ? (
          <div className="grid gap-1.5">
            {entries.slice(0, 4).map((entry, index) => (
              <button
                key={`${entry.scenario_id}-${entry.run_at}-${index}`}
                type="button"
                onClick={() => onSelect(entry)}
                className="group flex items-center gap-3 rounded-xl border border-transparent bg-ink-950/30 p-2.5 text-left transition hover:border-slate-700 hover:bg-slate-800/35"
              >
                <span className="w-8 shrink-0 font-mono text-[0.68rem] font-bold text-slate-500">{entry.scenario_id}</span>
                <span className="min-w-0 flex-1">
                  <span className="block text-[0.68rem] font-medium text-slate-400">{getStatusLabel(entry.status)}</span>
                  <span className="mt-1 flex items-center gap-1.5 text-[0.65rem] text-slate-500">
                    <time dateTime={entry.run_at} className="truncate">{formatBstTimestamp(entry.run_at)}</time>
                  </span>
                </span>
              </button>
            ))}
          </div>
        ) : !error ? (
          <div className="flex flex-col items-center px-4 py-8 text-center">
            <p className="text-xs font-medium text-slate-400">No analysis runs yet</p>
            <p className="mt-1 text-[0.68rem] text-slate-600">Completed scenario runs will appear here for review.</p>
          </div>
        ) : null}
      </div>
    </section>
  );
}
