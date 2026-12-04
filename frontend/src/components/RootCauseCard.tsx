import type { IncidentResult } from '../services/opsApi';
import { formatBstTimestamp, formatTechnicalValue } from './format';

interface RootCauseCardProps {
  result: IncidentResult;
}

export function RootCauseCard({ result }: RootCauseCardProps) {
  const cause = result.root_cause;

  return (
    <section className="panel p-4" aria-labelledby="root-cause-title">
      <div>
        <p className="eyebrow">Attribution</p>
        <h2 id="root-cause-title" className="mt-1.5 text-base font-semibold text-white">Root cause</h2>
      </div>

      {!cause ? (
        <div className="mt-4 rounded-xl border border-purple-400/20 bg-purple-400/[0.055] p-4" role="status">
          <h3 className="text-sm font-semibold text-purple-100">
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
        <div className="mt-4 space-y-3.5">
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <p className="mb-1.5 text-[0.68rem] font-medium uppercase tracking-wider text-slate-500">Culprit service</p>
              <p className="technical-value text-teal-200">{formatTechnicalValue(cause.service)}</p>
            </div>
            <div>
              <p className="mb-1.5 text-[0.68rem] font-medium uppercase tracking-wider text-slate-500">Changed field</p>
              <p className="technical-value text-purple-200">{formatTechnicalValue(cause.field)}</p>
            </div>
          </div>

          <div>
            <p className="mb-1.5 text-[0.68rem] font-medium uppercase tracking-wider text-slate-500">Configuration comparison</p>
            <div className="grid items-stretch gap-2 sm:grid-cols-[1fr_auto_1fr]">
              <div className="rounded-xl border border-slate-700/70 bg-ink-950/50 p-3">
                <p className="mb-1.5 text-[0.65rem] font-semibold uppercase tracking-wider text-slate-500">Before</p>
                <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-5 text-slate-300">{formatTechnicalValue(cause.before)}</pre>
              </div>
              <div className="flex items-center justify-center text-xs font-semibold tracking-widest text-slate-600 max-sm:rotate-90" aria-hidden="true">
                →
              </div>
              <div className="rounded-xl border border-amber-400/20 bg-amber-400/[0.045] p-3">
                <p className="mb-1.5 text-[0.65rem] font-semibold uppercase tracking-wider text-amber-300/70">After</p>
                <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-5 text-amber-100">{formatTechnicalValue(cause.after)}</pre>
              </div>
            </div>
          </div>

          <div className="grid gap-3 border-t border-slate-800/80 pt-3 sm:grid-cols-2">
            <div className="flex min-w-0 items-start gap-2.5">
              <div className="min-w-0">
                <p className="text-[0.65rem] uppercase tracking-wider text-slate-500">Commit</p>
                <p className="mt-0.5 break-all font-mono text-xs text-slate-300">{formatTechnicalValue(cause.commit)}</p>
              </div>
            </div>
            <div>
              <p className="text-[0.65rem] uppercase tracking-wider text-slate-500">Change timestamp</p>
              <time dateTime={cause.timestamp} className="mt-0.5 block text-xs leading-5 text-slate-300">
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
