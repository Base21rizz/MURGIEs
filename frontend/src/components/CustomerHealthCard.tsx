import type { IncidentResult } from '../services/opsApi';
import { normalizeSli } from './format';

interface CustomerHealthCardProps {
  result: IncidentResult;
}

/** Base zoom window for the burn bar: 99.0% – 100.0% (SLO-relevant range). */
const WINDOW_HI = 100.0;

/** Zoom window adapts downward when the SLI falls far below 99% so the bar stays readable. */
function windowLoFor(value: number | null): number {
  if (value === null || value >= 99) return 99.0;
  // sit 0.2pp below the value so the fill always has a visible sliver
  return Math.max(0, Math.floor(value * 10) / 10 - 0.2);
}

export function CustomerHealthCard({ result }: CustomerHealthCardProps) {
  const target = normalizeSli(result.slo_target ?? 99.9);
  const value = result.real_customer_sli === null ? null : normalizeSli(result.real_customer_sli);
  // Status derives from the numbers (never a green "Within SLO" when value < target).
  const below = value !== null && (result.slo_breached || value < target - 0.0005);
  const delta = value === null ? null : value - target;
  const deltaText = delta === null || Math.abs(delta) < 0.0005 ? 'at target' : `${delta > 0 ? '+' : '−'}${Math.abs(delta).toFixed(3)}pp`;

  // Position within the zoomed window (0 = window low, 1 = 100%).
  const windowLo = windowLoFor(value);
  const pos = value === null ? 0 : Math.min(1, Math.max(0, (value - windowLo) / (WINDOW_HI - windowLo)));
  const tickPos = Math.min(1, Math.max(0, (target - windowLo) / (WINDOW_HI - windowLo)));

  const badge = value === null
    ? { label: 'No data', cls: 'border-white/10 bg-white/[0.05] text-slate-400' }
    : below
      ? { label: 'Below SLO', cls: 'border-red-400/40 bg-red-400/10 text-red-300' }
      : { label: 'Within SLO', cls: 'border-emerald-400/40 bg-emerald-400/10 text-emerald-300' };

  return (
    <section
      className="flex h-full min-h-0 flex-col p-3.5"
      aria-labelledby="customer-health-title"
    >
      {/* Single header: left-aligned title, inline status badge top-right */}
      <div className="flex shrink-0 items-center justify-between gap-3">
        <h2 id="customer-health-title" className="text-xs font-medium text-slate-300">Real-customer SLI</h2>
        <span className={`rounded border px-1.5 py-0.5 text-[0.6rem] font-semibold uppercase tracking-wider ${badge.cls}`} role="status">
          {badge.label}
        </span>
      </div>

      {value === null ? (
        <p className="mt-4 text-xs leading-5 text-slate-500">
          The available evidence does not include a real-customer SLI value. Missing telemetry is not counted as success or failure.
        </p>
      ) : (
        <>
          {/* Primary figure with the delta inline */}
          <div className="mt-3 flex min-w-0 flex-wrap items-baseline gap-x-3">
            <p className="font-mono text-[1.7rem] font-semibold leading-none tabular-nums tracking-normal text-white">
              {value.toFixed(3)}%
            </p>
            <p className={`font-mono text-xs tabular-nums ${delta !== null && delta < -0.0005 ? 'text-red-400' : delta !== null && delta > 0.0005 ? 'text-emerald-400' : 'text-slate-500'}`}>
              {deltaText}
            </p>
          </div>

          {/* Thin flat burn bar, zoomed to the relevant window, crisp target tick */}
          <div className="mt-5">
            <div
              className="relative h-[5px] w-full overflow-visible rounded-[2px] bg-slate-800"
              role="progressbar"
              aria-label={`Real-customer SLI within the ${windowLo.toFixed(1)}–${WINDOW_HI.toFixed(1)}% window`}
              aria-valuemin={windowLo}
              aria-valuemax={WINDOW_HI}
              aria-valuenow={Number(value.toFixed(3))}
              aria-valuetext={`${value.toFixed(3)} percent; SLO target ${target.toFixed(3)} percent`}
            >
              <div
                className={`absolute inset-y-0 left-0 rounded-[2px] ${below ? 'bg-red-500' : 'bg-emerald-500'}`}
                style={{ width: `${(pos * 100).toFixed(2)}%` }}
              />
              <div
                className="absolute -top-[3px] h-[11px] w-px bg-slate-200"
                style={{ left: `${(tickPos * 100).toFixed(2)}%` }}
                aria-hidden="true"
              >
                <span className="sr-only">SLO target</span>
              </div>
            </div>
          </div>

          {/* Muted metadata footer, pinned to the bottom — no dead space */}
          <p className="mt-auto pt-3 font-mono text-[0.65rem] tabular-nums text-slate-500">
            Target: {target.toFixed(3)}% · Window: {windowLo.toFixed(1)}–{WINDOW_HI.toFixed(1)}%
          </p>

          {(result.canary_filtered || result.canary_note) && (
            <p className="mt-1.5 text-[0.65rem] leading-4 text-amber-200/70">
              Canary noise filtered — {result.canary_note || 'synthetic canary traffic is excluded from this measurement.'}
            </p>
          )}
        </>
      )}
    </section>
  );
}
