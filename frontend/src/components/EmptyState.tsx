import { ArrowLeft, Radar, ShieldCheck } from 'lucide-react';

interface EmptyStateProps {
  scenarioTitle?: string;
}

export function EmptyState({ scenarioTitle }: EmptyStateProps) {
  return (
    <section className="panel relative flex min-h-[26rem] items-center justify-center overflow-hidden px-6 py-12 text-center" aria-label="No incident analysis selected">
      <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(circle_at_center,rgba(16,185,129,0.07),transparent_55%)]" />
      <div className="relative max-w-md">
        <div className="mx-auto flex h-16 w-16 items-center justify-center rounded-2xl border border-emerald-400/20 bg-emerald-400/[0.07] text-emerald-300 shadow-glow">
          <Radar aria-hidden="true" className="h-7 w-7" />
        </div>
        <p className="eyebrow mt-6">Ready for analysis</p>
        <h2 className="mt-2 text-xl font-semibold tracking-tight text-white">
          {scenarioTitle ? `Investigate ${scenarioTitle}` : 'Select an incident scenario'}
        </h2>
        <p className="mt-3 text-sm leading-6 text-slate-400">
          Run the selected scenario to correlate customer health, change evidence, and safety constraints into one operator briefing.
        </p>
        <div className="mt-6 inline-flex items-center gap-2 rounded-lg border border-slate-700/70 bg-ink-950/40 px-3.5 py-2 text-xs text-slate-400">
          <ArrowLeft aria-hidden="true" className="h-3.5 w-3.5 text-emerald-400 max-lg:hidden" />
          Choose a scenario, then select <span className="font-semibold text-slate-200">Run Incident Analysis</span>
        </div>
        <p className="mt-5 flex items-center justify-center gap-1.5 text-[0.68rem] text-slate-600">
          <ShieldCheck aria-hidden="true" className="h-3.5 w-3.5" />
          Analysis is read-only and preserves human decision control.
        </p>
      </div>
    </section>
  );
}
