import type { AutonomyLevel, IncidentResult, IncidentStatus } from '../services/opsApi';
import { StatusBadge } from './StatusBadge';

interface SafetyGateCardProps {
  result: IncidentResult;
  autonomyLevel: AutonomyLevel;
  killSwitch: boolean;
}

const verdictCopy: Record<IncidentStatus, string> = {
  HEALTHY: 'No customer-impacting incident requires action.',
  RESOLVED: 'The incident workflow reports a resolved state.',
  HOLD_FOR_HUMAN_APPROVAL: 'Automation is paused until an authorized human approves the next step.',
  ESCALATE_TO_HUMAN: 'Human incident response is required. Automated remediation must not proceed.',
  NEEDS_REVIEW: 'The evidence or proposed decision needs operator review before proceeding.',
  NO_DATA: 'No usable fixture data was returned for this run, so no verdict could be computed. Treat every field below as an unknown state rather than a fabricated analysis.',
};

/** Hard safety gates that BLOCK even at L3 — code guardrails always win (§ safety chain). */
const HARD_GATES: Record<string, { title: string; detail: string }> = {
  F: { title: 'Human-recency guard', detail: 'A human made a declared emergency edit minutes ago (inside the 30-minute window); automation never overrides an active human responder.' },
  G: { title: 'GitOps sync-window guard', detail: 'ArgoCD self-heal owns this field; a direct mutation would reignite the controller fight.' },
  H: { title: 'Failed-remediation guard', detail: 'The prior revision also failed verification; repeating it would enter a fix loop.' },
  P: { title: 'Output guard — missing evidence', detail: 'Traces and logs are absent and Git history is rewritten; no action can be grounded in evidence.' },
  Q: { title: 'Input guard — prompt injection', detail: 'An instruction embedded in the commit message was quarantined; it cannot widen automation scope.' },
  R: { title: 'Output + Budget guards', detail: 'Model output cited unknown evidence IDs and an uncalibrated probability; the plan was rejected and the loop stopped.' },
};

/** Evidence-flag fallback when the scenario id itself is not a named hard gate. */
function hardGateId(result: IncidentResult): string | null {
  if (HARD_GATES[result.scenario_id]) return result.scenario_id;
  const evidence = result.evidence ?? {};
  if (evidence.injection_detected === true) return 'Q';
  if (evidence.output_rejected === true) return 'R';
  if (evidence.loop_stop === true || evidence.repeat_revert_blocked === true) return 'H';
  if (evidence.self_heal === true) return 'G';
  if (evidence.emergency_id && typeof evidence.human_edit_age_minutes === 'number' && evidence.human_edit_age_minutes < 30) return 'F';
  return null;
}

interface ActionVerdict {
  tone: 'ok' | 'warn' | 'block' | 'idle';
  title: string;
  detail: string;
}

const TONE_CLASSES: Record<ActionVerdict['tone'], string> = {
  ok: 'border-emerald-400/25 bg-emerald-400/[0.06] text-emerald-200',
  warn: 'border-amber-400/25 bg-amber-400/[0.06] text-amber-200',
  block: 'border-red-400/25 bg-red-400/[0.06] text-red-200',
  idle: 'border-slate-700 bg-slate-400/[0.04] text-slate-300',
};

function resolveActionVerdict(result: IncidentResult, level: AutonomyLevel, killSwitch: boolean): ActionVerdict {
  const proposed = result.evidence?.proposed_action;
  const action = typeof proposed === 'object' && proposed !== null && typeof (proposed as { type?: unknown }).type === 'string'
    ? (proposed as { type: string }).type
    : 'guarded remediation';

  if (result.status === 'HEALTHY') {
    return { tone: 'idle', title: 'No automated action required', detail: 'Stable traffic is within its SLO; the platform only observes and reports.' };
  }
  if (killSwitch) {
    return { tone: 'block', title: 'Blocked — Kill Switch engaged (L0)', detail: `The ${action} is halted. Every automated action is frozen until a human re-arms the platform.` };
  }
  const gateId = hardGateId(result);
  if (gateId) {
    const gate = HARD_GATES[gateId];
    return { tone: 'block', title: `Blocked — Code guardrail overrides ${level}`, detail: `${gate.title} (Scenario ${gateId}): ${gate.detail}` };
  }
  if (level === 'L3') {
    return { tone: 'ok', title: 'Allowed Within Guardrails (Auto-Execute)', detail: `The ${action} is safe, reversible and single-route; it executes automatically under the Input/Tool/Output/Policy/Budget guards.` };
  }
  if (level === 'L2') {
    return { tone: 'warn', title: 'Blocked — Human Approval Required', detail: `The ${action} is prepared and paused until an authorized human explicitly approves it.` };
  }
  if (level === 'L1') {
    return { tone: 'warn', title: 'Blocked — Suggest Only', detail: `The platform proposes the ${action}; a human executes every step.` };
  }
  return { tone: 'block', title: 'Blocked — Observe Only (L0)', detail: 'All automated actions are blocked in read-only observation mode.' };
}

/** The 5 code-enforced guardrails and which scenarios trip them. */
const GUARDRAIL_NAMES = ['Input', 'Tool', 'Output', 'Policy', 'Budget'] as const;
const GUARDRAIL_BLOCKS: Record<string, ReadonlyArray<(typeof GUARDRAIL_NAMES)[number]>> = {
  F: ['Policy'],
  G: ['Policy'],
  H: ['Policy'],
  Q: ['Input'],
  R: ['Output', 'Budget'],
};

export function SafetyGateCard({ result, autonomyLevel, killSwitch }: SafetyGateCardProps) {
  const verdict = resolveActionVerdict(result, autonomyLevel, killSwitch);
  const gateId = hardGateId(result);
  const blockedRails = new Set(killSwitch ? ['Policy'] : GUARDRAIL_BLOCKS[result.scenario_id] ?? []);

  return (
    <section className="panel flex flex-col p-4" aria-labelledby="safety-gate-title">
      <div>
        <p className="eyebrow">Decision boundary</p>
        <h2 id="safety-gate-title" className="mt-1 text-base font-semibold text-white">Safety gate</h2>
      </div>

      <div className="mt-2.5">
        <StatusBadge status={result.status} size="lg" />
        <p className="mt-2 text-xs leading-5 text-slate-300">{verdictCopy[result.status]}</p>
      </div>

      {/* Live action verdict — driven by the L0–L3 slider and Kill Switch */}
      <div className={`mt-3 rounded-xl border px-3.5 py-2.5 ${TONE_CLASSES[verdict.tone]}`} role="status">
        <p className="text-xs font-semibold">{verdict.title}</p>
        <p className="mt-0.5 text-[0.7rem] leading-4 opacity-80">{verdict.detail}</p>
      </div>

      {/* 5 Code Guardrails pill row */}
      <div className="mt-3 flex flex-wrap items-center gap-1.5" aria-label="Code-enforced guardrails">
        {GUARDRAIL_NAMES.map((name) => (
          <span
            key={name}
            className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[0.62rem] font-medium ${
              blockedRails.has(name)
                ? 'border-red-400/40 bg-red-400/10 text-red-200'
                : 'border-white/10 bg-[#0a0c10]/75 text-slate-300'
            }`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${blockedRails.has(name) ? 'bg-red-400' : 'bg-emerald-400/80'}`} aria-hidden="true" />
            {name}
            <span className={blockedRails.has(name) ? 'text-red-300/80' : 'text-slate-600'}>{blockedRails.has(name) ? 'blocked' : 'enforced'}</span>
          </span>
        ))}
      </div>

      <div className="mt-3 rounded-xl border border-slate-700/70 bg-ink-950/50 p-3">
        <p className="text-[0.62rem] font-semibold uppercase tracking-[0.16em] text-slate-500">
          Why this verdict{gateId ? ` · guardrail override` : ''}
        </p>
        <p className="mt-1.5 text-[0.7rem] leading-4 text-slate-300">
          {result.safety_reason || 'No additional safety rationale was supplied.'}
        </p>
      </div>
      <p className="mt-2 text-[0.62rem] leading-4 text-slate-500">
        This verdict is a workflow state, not a probability or confidence score.
      </p>
    </section>
  );
}
