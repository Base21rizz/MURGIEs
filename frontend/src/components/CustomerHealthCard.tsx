import { Activity, CheckCircle2, Filter, TriangleAlert } from 'lucide-react';
import type { IncidentResult } from '../services/opsApi';
import { formatSli, normalizeSli } from './format';

interface CustomerHealthCardProps {
  result: IncidentResult;
}

export function CustomerHealthCard({ result }: CustomerHealthCardProps) {
  const target = normalizeSli(result.slo_target ?? 99.9);
  const value = result.real_customer_sli === null ? null : normalizeSli(result.real_customer_sli);
  const breached = result.slo_breached;
  const delta = value === null ? null : value - target;
  const deltaText = delta === null || Math.abs(delta) < 0.0005
    ? 'At target'
    : `${delta > 0 ? '+' : '−'}${Math.abs(delta).toFixed(3)} percentage points vs target`;

  return (
    <section className="panel p-5 sm:p-6" aria-labelledby="customer-health-title">
      <div className="flex items-start justify-between gap-4">
        <div>
          <p className="eyebrow">Customer experience</p>
          <h2 id="customer-health-title" className="mt-1.5 text-base font-semibold text-white">Real-customer SLI</h2>
        </div>
        <div className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl ${value === null ? 'bg-slate-400/10 text-slate-300' : breached ? 'bg-red-400/10 text-red-300' : 'bg-emerald-400/10 text-emerald-300'}`}>
          <Activity aria-hidden="true" className="h-[1.125rem] w-[1.125rem]" />
        </div>
      </div>

      {value === null ? (
        <div className="mt-7 rounded-xl border border-dashed border-slate-700 bg-ink-950/30 px-4 py-6 text-center">
          <p className="text-sm font-medium text-slate-300">No customer SLI measurement</p>
          <p className="mt-1 text-xs leading-5 text-slate-500">The available evidence does not include a real-customer SLI value.</p>
        </div>
      ) : (
        <>
          <div className="mt-5 flex flex-wrap items-end justify-between gap-3">
            <p className="font-mono text-3xl font-semibold tracking-tight text-white sm:text-4xl">{formatSli(value)}</p>
            <p className="pb-1 text-xs text-slate-400">Target <span className="font-mono font-semibold text-slate-200">{target.toFixed(3)}%</span></p>
          </div>

          <div className="relative mt-6 pt-1">
            <div
              className="h-2.5 overflow-hidden rounded-full bg-slate-800"
              role="progressbar"
              aria-label="Real-customer SLI on a zero to one hundred percent scale"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={Number(value.toFixed(3))}
              aria-valuetext={`${value.toFixed(3)} percent; SLO target ${target.toFixed(3)} percent`}
            >
              <div
                className={`h-full rounded-full transition-[width] duration-500 ${breached ? 'bg-gradient-to-r from-amber-500 to-red-400' : 'bg-gradient-to-r from-teal-500 to-emerald-300'}`}
                style={{ width: `${Math.min(100, Math.max(0, value))}%` }}
              />
            </div>
            <div
              className="absolute -top-1 h-6 w-0.5 rounded-full bg-white shadow-[0_0_0_2px_rgba(10,17,32,0.8)]"
              style={{ left: `${Math.min(100, Math.max(0, target))}%` }}
              aria-hidden="true"
            >
              <span className="sr-only">SLO target marker</span>
            </div>
          </div>
          <div className="mt-2 flex justify-between gap-3 text-[0.62rem] text-slate-600">
            <span>0–100% scale</span>
            <span>White marker = SLO target</span>
          </div>
          <p className="mt-3 text-xs font-medium text-slate-400">{deltaText}</p>
        </>
      )}

      <div className={`mt-5 flex items-start gap-2.5 rounded-xl border px-3.5 py-3 ${value === null ? 'border-slate-700 bg-slate-400/[0.04] text-slate-300' : breached ? 'border-red-400/20 bg-red-400/[0.06] text-red-200' : 'border-emerald-400/20 bg-emerald-400/[0.06] text-emerald-200'}`} role="status">
        {value === null || breached ? <TriangleAlert aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" /> : <CheckCircle2 aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />}
        <div>
          <p className="text-xs font-semibold">{value === null ? 'SLI unavailable' : breached ? 'SLO breached' : 'Within SLO'}</p>
          <p className="mt-0.5 text-[0.7rem] leading-5 opacity-80">
            {value === null
              ? 'No numeric SLO comparison is available. Missing telemetry is not counted as success or failure.'
              : breached
                ? 'Real customers are below the configured service-level objective.'
                : 'The measured real-customer SLI meets the configured objective.'}
          </p>
        </div>
      </div>

      {(result.canary_filtered || result.canary_note) && (
        <div className="mt-3 flex items-start gap-2.5 rounded-xl border border-sky-400/15 bg-sky-400/[0.05] px-3.5 py-3 text-sky-200/80">
          <Filter aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <p className="text-[0.7rem] leading-5">
            <span className="font-semibold text-sky-200">Canary noise filtered. </span>
            {result.canary_note || 'Synthetic canary traffic is excluded from the real-customer measurement.'}
          </p>
        </div>
      )}
    </section>
  );
}
