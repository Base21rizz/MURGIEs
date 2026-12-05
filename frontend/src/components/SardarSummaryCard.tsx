import { ChevronDown } from 'lucide-react';
import type { IncidentResult, IncidentStatus } from '../services/opsApi';

interface SardarSummaryCardProps {
  result: IncidentResult;
}

/**
 * Operator next-step tips: presentational guidance keyed off the API status —
 * the browser never invents decisions, percentages or remediations.
 */
const OPERATOR_TIPS: Record<IncidentStatus, string> = {
  HEALTHY: 'No action needed right now — the SLO is currently met. Keep an eye on the canary traffic separately.',
  RESOLVED: 'Recovery is verified — only a human can close the incident, so confirm and close when satisfied.',
  HOLD_FOR_HUMAN_APPROVAL: 'Your move: review the attributed commit and approve or reject the proposed revert — automation will not act without you.',
  ESCALATE_TO_HUMAN: 'Automation stopped on purpose. Take over from here — the full evidence bundle is attached below for your investigation.',
  NEEDS_REVIEW: 'The evidence is too thin for an automatic call — fill the named evidence gaps before deciding anything.',
  NO_DATA: 'The fixture data could not be analyzed — nothing below is a measured result for this run.',
};

/** Friendly wording for raw workflow enums (display only, never invented). */
const FRIENDLY_STATUS: Record<IncidentStatus, string> = {
  HEALTHY: 'healthy',
  RESOLVED: 'resolved',
  HOLD_FOR_HUMAN_APPROVAL: 'held for human approval',
  ESCALATE_TO_HUMAN: 'escalated to a human',
  NEEDS_REVIEW: 'flagged for review',
  NO_DATA: 'missing data',
};

/**
 * Strip the robotic prefixes and swap raw enums for plain words.
 * The status sentence duplicates the badge; the rest is the briefing itself.
 */
function humanize(raw: string, status: IncidentStatus): string {
  let text = raw
    .replace(/^Sardar Summary:\s*/i, '')
    .replace(new RegExp(`^Scenario [\\w-]+ is currently ${status}\\.\\s*`, 'i'), '')
    .replace(/^Status:\s*[\w_]+\.\s*/i, '')
    .trim();
  for (const [key, friendly] of Object.entries(FRIENDLY_STATUS as Record<string, string>)) {
    text = text.split(key).join(friendly);
  }
  return text;
}

export function SardarSummaryCard({ result }: SardarSummaryCardProps) {
  const status = result.status;
  const summary = humanize(result.ai_summary || '', status);
  const recommended = result.recommended_solution;

  return (
    <section className="flex h-full min-h-0 flex-col" aria-labelledby="sardar-summary-title">
      <div className="flex min-h-0 flex-1 flex-col p-4 pb-3">
        <p className="eyebrow shrink-0">Sardar AI · plain-English briefing</p>
        <h2 id="sardar-summary-title" className="mt-1 shrink-0 text-base font-semibold text-white">What the operator should know</h2>

        {/* The briefing itself: the full text is always available — the block
            scrolls (invisibly) only when a narrative is genuinely longer than
            the card, so nothing is ever cut mid-sentence. */}
        <p className="scrollbar-subtle mt-2.5 min-h-0 flex-1 overflow-y-auto whitespace-pre-wrap pr-1 text-xs leading-5 text-slate-300">
          {summary || 'No incident summary was supplied. Review the raw evidence before making a decision.'}
        </p>

        {/* Operator next steps, derived from API fields only */}
        <div className="shrink-0 space-y-1.5 pt-2.5">
          {recommended && (
            <p className="rounded-lg border border-cyan-300/20 bg-cyan-300/[0.05] px-2.5 py-1.5 text-[0.65rem] leading-4 text-cyan-100/90">
              <span className="font-semibold text-cyan-300">Recommended next step: </span>
              {recommended}
            </p>
          )}
          <p className="rounded-lg border border-white/[0.07] bg-white/[0.04] px-2.5 py-1.5 text-[0.65rem] leading-4 text-slate-300">
            <span className="font-semibold text-slate-100">What to do now: </span>
            {OPERATOR_TIPS[status]}
          </p>
        </div>
      </div>

      <details className="group shrink-0 border-t border-slate-800/80 bg-ink-950/25">
        <summary className="flex cursor-pointer list-none items-center justify-between gap-4 px-4 py-2.5 text-[0.68rem] font-medium text-slate-400 transition hover:bg-slate-800/25 hover:text-slate-200 [&::-webkit-details-marker]:hidden">
          <span>Raw telemetry &amp; audit details</span>
          <ChevronDown aria-hidden="true" className="h-3.5 w-3.5 transition-transform group-open:rotate-180" />
        </summary>
        <div className="border-t border-slate-800/60 px-4 py-3">
          <p className="mb-2 text-[0.62rem] leading-4 text-slate-500">
            Unmodified incident result returned by the operations API. Technical values are shown for audit and troubleshooting.
          </p>
          <pre className="scrollbar-subtle max-h-32 overflow-auto rounded-lg border border-slate-800 bg-ink-950/80 p-3 font-mono text-[0.62rem] leading-4 text-slate-300">
            {JSON.stringify(result, null, 2)}
          </pre>
        </div>
      </details>
    </section>
  );
}
