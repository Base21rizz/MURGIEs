import { Braces, ChevronDown, Sparkles } from 'lucide-react';
import type { IncidentResult } from '../services/opsApi';

interface SardarSummaryCardProps {
  result: IncidentResult;
}

export function SardarSummaryCard({ result }: SardarSummaryCardProps) {
  return (
    <section className="panel overflow-hidden" aria-labelledby="sardar-summary-title">
      <div className="p-5 sm:p-6">
        <div className="flex items-start gap-3.5">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-teal-400/20 bg-gradient-to-br from-teal-400/15 to-emerald-400/5 text-teal-300">
            <Sparkles aria-hidden="true" className="h-5 w-5" />
          </div>
          <div className="min-w-0">
            <p className="eyebrow">Sardar AI · plain-English briefing</p>
            <h2 id="sardar-summary-title" className="mt-1.5 text-base font-semibold text-white">What the operator should know</h2>
          </div>
        </div>
        <p className="mt-5 whitespace-pre-wrap text-sm leading-7 text-slate-300">
          {result.ai_summary || 'No incident summary was supplied. Review the raw evidence before making a decision.'}
        </p>
      </div>

      <details className="group border-t border-slate-800/80 bg-ink-950/25">
        <summary className="flex cursor-pointer list-none items-center justify-between gap-4 px-5 py-4 text-xs font-medium text-slate-400 transition hover:bg-slate-800/25 hover:text-slate-200 sm:px-6 [&::-webkit-details-marker]:hidden">
          <span className="flex items-center gap-2">
            <Braces aria-hidden="true" className="h-4 w-4 text-slate-500" />
            Raw Telemetry &amp; Audit Details
          </span>
          <ChevronDown aria-hidden="true" className="h-4 w-4 transition-transform group-open:rotate-180" />
        </summary>
        <div className="border-t border-slate-800/60 px-5 py-4 sm:px-6">
          <p className="mb-3 text-[0.68rem] leading-5 text-slate-500">
            Unmodified incident result returned by the operations API. Technical values are shown for audit and troubleshooting.
          </p>
          <pre className="scrollbar-subtle max-h-[30rem] overflow-auto rounded-xl border border-slate-800 bg-ink-950/80 p-4 font-mono text-[0.7rem] leading-5 text-slate-300">
            {JSON.stringify(result, null, 2)}
          </pre>
        </div>
      </details>
    </section>
  );
}
