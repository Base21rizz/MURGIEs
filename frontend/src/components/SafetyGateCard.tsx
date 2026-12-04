import { ShieldCheck } from 'lucide-react';
import type { IncidentResult, IncidentStatus } from '../services/opsApi';
import { StatusBadge } from './StatusBadge';

interface SafetyGateCardProps {
  result: IncidentResult;
}

const verdictCopy: Record<IncidentStatus, string> = {
  HEALTHY: 'No customer-impacting incident requires action.',
  RESOLVED: 'The incident workflow reports a resolved state.',
  HOLD_FOR_HUMAN_APPROVAL: 'Automation is paused until an authorized human approves the next step.',
  ESCALATE_TO_HUMAN: 'Human incident response is required. Automated remediation must not proceed.',
  NEEDS_REVIEW: 'The evidence or proposed decision needs operator review before proceeding.',
  NO_DATA: 'No usable fixture data was returned for this run, so no verdict could be computed. Treat every field below as an unknown state rather than a fabricated analysis.',
};

export function SafetyGateCard({ result }: SafetyGateCardProps) {
  return (
    <section className="panel p-5 sm:p-6" aria-labelledby="safety-gate-title">
      <div className="flex items-start justify-between gap-4">
        <div>
          <p className="eyebrow">Decision boundary</p>
          <h2 id="safety-gate-title" className="mt-1.5 text-base font-semibold text-white">Safety gate</h2>
        </div>
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-amber-400/10 text-amber-300">
          <ShieldCheck aria-hidden="true" className="h-[1.125rem] w-[1.125rem]" />
        </div>
      </div>

      <div className="mt-5">
        <StatusBadge status={result.status} size="lg" />
        <p className="mt-4 text-sm font-medium leading-6 text-slate-200">{verdictCopy[result.status]}</p>
      </div>

      <div className="mt-5 rounded-xl border border-slate-700/70 bg-ink-950/50 p-4">
        <p className="text-[0.65rem] font-semibold uppercase tracking-[0.16em] text-slate-500">Why this verdict</p>
        <p className="mt-2 text-xs leading-5 text-slate-300">
          {result.safety_reason || 'No additional safety rationale was supplied.'}
        </p>
      </div>
      <p className="mt-4 text-[0.68rem] leading-5 text-slate-500">
        This verdict is a workflow state, not a probability or confidence score.
      </p>
    </section>
  );
}
