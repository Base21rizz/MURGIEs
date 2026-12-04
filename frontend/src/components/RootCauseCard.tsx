import { ArrowRight, GitCommitHorizontal, SearchX, ServerCog } from 'lucide-react';
import type { IncidentResult } from '../services/opsApi';
import { formatBstTimestamp, formatTechnicalValue } from './format';

interface RootCauseCardProps {
  result: IncidentResult;
}

export function RootCauseCard({ result }: RootCauseCardProps) {
  const cause = result.root_cause;

  return (
    <section className="panel p-5 sm:p-6" aria-labelledby="root-cause-title">
      <div className="flex items-start justify-between gap-4">
        <div>
          <p className="eyebrow">Attribution</p>
          <h2 id="root-cause-title" className="mt-1.5 text-base font-semibold text-white">Root cause</h2>
        </div>
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-purple-400/10 text-purple-300">
          <ServerCog aria-hidden="true" className="h-[1.125rem] w-[1.125rem]" />
        </div>
      </div>

      {!cause ? (
        <div className="mt-5 rounded-xl border border-purple-400/20 bg-purple-400/[0.055] p-5" role="status">
          <SearchX aria-hidden="true" className="h-6 w-6 text-purple-300" />
          <h3 className="mt-3 text-sm font-semibold text-purple-100">
            {result.status === 'HEALTHY'
              ? 'No Configuration Cause Asserted'
              : result.status === 'NO_DATA'
                ? 'No Fixture Data Available'
                : 'Needs Human Review — Insufficient Evidence'}
          </h3>
          <p className="mt-2 text-xs leading-5 text-purple-200/65">
            {result.status === 'HEALTHY'
              ? 'No configuration rollback is supported. Review the operational evidence without inventing a config change.'
              : result.status === 'NO_DATA'
                ? 'The scenario fixture could not be loaded, so no attribution was attempted. Nothing below is a measured result for this run.'
                : 'No root cause is supported strongly enough by the available evidence. Avoid making a change until an operator investigates.'}
          </p>
        </div>
      ) : (
        <div className="mt-5 space-y-5">
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <p className="mb-2 text-[0.68rem] font-medium uppercase tracking-wider text-slate-500">Culprit service</p>
              <p className="technical-value text-teal-200">{formatTechnicalValue(cause.service)}</p>
            </div>
            <div>
              <p className="mb-2 text-[0.68rem] font-medium uppercase tracking-wider text-slate-500">Changed field</p>
              <p className="technical-value text-purple-200">{formatTechnicalValue(cause.field)}</p>
            </div>
          </div>

          <div>
            <p className="mb-2 text-[0.68rem] font-medium uppercase tracking-wider text-slate-500">Configuration comparison</p>
            <div className="grid items-stretch gap-2 sm:grid-cols-[1fr_auto_1fr]">
              <div className="rounded-xl border border-slate-700/70 bg-ink-950/50 p-3.5">
                <p className="mb-2 text-[0.65rem] font-semibold uppercase tracking-wider text-slate-500">Before</p>
                <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-5 text-slate-300">{formatTechnicalValue(cause.before)}</pre>
              </div>
              <div className="flex items-center justify-center text-slate-600 max-sm:rotate-90">
                <ArrowRight aria-hidden="true" className="h-4 w-4" />
              </div>
              <div className="rounded-xl border border-amber-400/20 bg-amber-400/[0.045] p-3.5">
                <p className="mb-2 text-[0.65rem] font-semibold uppercase tracking-wider text-amber-300/70">After</p>
                <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-5 text-amber-100">{formatTechnicalValue(cause.after)}</pre>
              </div>
            </div>
          </div>

          <div className="grid gap-3 border-t border-slate-800/80 pt-4 sm:grid-cols-2">
            <div className="flex min-w-0 items-start gap-2.5">
              <GitCommitHorizontal aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-slate-500" />
              <div className="min-w-0">
                <p className="text-[0.65rem] uppercase tracking-wider text-slate-500">Commit</p>
                <p className="mt-1 break-all font-mono text-xs text-slate-300">{formatTechnicalValue(cause.commit)}</p>
              </div>
            </div>
            <div>
              <p className="text-[0.65rem] uppercase tracking-wider text-slate-500">Change timestamp</p>
              <time dateTime={cause.timestamp} className="mt-1 block text-xs leading-5 text-slate-300">
                {formatBstTimestamp(cause.timestamp)}
              </time>
            </div>
          </div>

          {cause.summary && <p className="text-xs leading-5 text-slate-400">{cause.summary}</p>}
        </div>
      )}
    </section>
  );
}
