import { ChevronDown } from 'lucide-react';
import type { IncidentResult } from '../services/opsApi';

interface SardarSummaryCardProps {
  result: IncidentResult;
}

export function SardarSummaryCard({ result }: SardarSummaryCardProps) {
  return (
    <section className="panel overflow-hidden" aria-labelledby="sardar-summary-title">
      <div className="p-4">
        <div>
          <p className="eyebrow">Sardar AI · plain-English briefing</p>
          <h2 id="sardar-summary-title" className="mt-1.5 text-base font-semibold text-white">What the operator should know</h2>
        </div>
        <p className="mt-4 line-clamp-6 whitespace-pre-wrap text-xs leading-6 text-slate-300">
          {result.ai_summary || 'No incident summary was supplied. Review the raw evidence before making a decision.'}
        </p>
      </div>

      <details className="group border-t border-slate-800/80 bg-ink-950/25">
        <summary className="flex cursor-pointer list-none items-center justify-between gap-4 px-5 py-4 text-xs font-medium text-slate-400 transition hover:bg-slate-800/25 hover:text-slate-200 sm:px-6 [&::-webkit-details-marker]:hidden">
          <span>Raw Telemetry &amp; Audit Details</span>
          <ChevronDown aria-hidden="true" className="h-4 w-4 transition-transform group-open:rotate-180" />
        </summary>
        <div className="border-t border-slate-800/60 px-5 py-4 sm:px-6">
          <p className="mb-3 text-[0.68rem] leading-5 text-slate-500">
            Unmodified incident result returned by the operations API. Technical values are shown for audit and troubleshooting.
          </p>
          <pre className="scrollbar-subtle max-h-40 overflow-auto rounded-xl border border-slate-800 bg-ink-950/80 p-4 font-mono text-[0.7rem] leading-5 text-slate-300">
            {JSON.stringify(result, null, 2)}
          </pre>
        </div>
      </details>
    </section>
  );
}
