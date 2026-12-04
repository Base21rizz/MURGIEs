import type { AutonomyLevel } from '../services/opsApi';

interface AutonomyControlProps {
  level: AutonomyLevel;
  onChange: (level: AutonomyLevel) => void;
  /** True while the Kill Switch is engaged: slider locked at L0 until Re-arm. */
  killSwitch: boolean;
  onEngageKillSwitch: () => void;
  onRearm: () => void;
}

interface LevelSpec {
  id: AutonomyLevel;
  name: string;
  explain: string;
  activeClass: string;
  textClass: string;
}

const LEVELS: LevelSpec[] = [
  {
    id: 'L0',
    name: 'Observe',
    explain: 'Watch only / read-only; all automated actions blocked',
    activeClass: 'border-slate-300/40 bg-slate-400/15 text-slate-100',
    textClass: 'text-slate-400',
  },
  {
    id: 'L1',
    name: 'Suggest',
    explain: 'AI proposes diagnosis & Git revert PR; human executes',
    activeClass: 'border-sky-300/50 bg-sky-400/15 text-sky-100',
    textClass: 'text-sky-300/80',
  },
  {
    id: 'L2',
    name: 'Approval',
    explain: 'AI prepares fix and pauses for explicit named human approval',
    activeClass: 'border-amber-300/60 bg-amber-400/15 text-amber-100',
    textClass: 'text-amber-300/80',
  },
  {
    id: 'L3',
    name: 'Guardrailed',
    explain: 'Auto-executes safe, reversible single-route actions within code guardrails',
    activeClass: 'border-emerald-300/60 bg-emerald-400/15 text-emerald-100',
    textClass: 'text-emerald-300/80',
  },
];

/**
 * Autonomy & Guardrail Control: a 4-stop L0–L3 slider with a live one-line
 * explanation, plus a prominent red Kill Switch that snaps autonomy to L0,
 * locks the slider, and stays locked until "Re-arm" is clicked.
 */
export function AutonomyControl({ level, onChange, killSwitch, onEngageKillSwitch, onRearm }: AutonomyControlProps) {
  const active = LEVELS.find((entry) => entry.id === level) ?? LEVELS[0];

  return (
    <div className="flex items-center gap-2.5" role="group" aria-label="Autonomy and guardrail control">
      <div className="flex min-w-0 flex-col gap-1">
        {/* 4-stop slider with connector ticks */}
        <div
          className={`flex items-center rounded-lg border border-white/10 bg-black/25 p-1 transition-opacity ${killSwitch ? 'pointer-events-none opacity-40' : ''}`}
          aria-disabled={killSwitch}
        >
          {LEVELS.map((entry, index) => (
            <div key={entry.id} className="flex items-center">
              <button
                type="button"
                onClick={() => onChange(entry.id)}
                aria-pressed={level === entry.id}
                aria-label={`${entry.id} — ${entry.name}`}
                title={`${entry.id} — ${entry.name}: ${entry.explain}`}
                className={`rounded-md border px-2 py-1 font-mono text-[0.68rem] font-bold transition ${
                  level === entry.id ? entry.activeClass : `border-transparent text-slate-500 hover:text-slate-300`
                }`}
              >
                {entry.id}
              </button>
              {index < LEVELS.length - 1 && <span className="h-px w-1.5 bg-white/15" aria-hidden="true" />}
            </div>
          ))}
        </div>
        {/* 1-line live explanation of the selected level */}
        <p className={`truncate text-[0.6rem] leading-3 ${killSwitch ? 'text-red-300/90' : active.textClass}`}>
          {killSwitch
            ? 'Kill Switch engaged — autonomy locked at L0 until Re-arm'
            : `${active.id} — ${active.name}: ${active.explain}`}
        </p>
      </div>

      {/* Prominent red Kill Switch / Re-arm */}
      {!killSwitch ? (
        <button
          type="button"
          onClick={onEngageKillSwitch}
          className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg border border-red-400/50 bg-red-500/15 px-3 text-[0.68rem] font-bold uppercase tracking-wider text-red-200 shadow-lg shadow-red-950/30 transition hover:bg-red-500/30 hover:text-red-100"
          title="Halt all automated actions and snap autonomy to L0"
        >
          <span className="h-2 w-2 rounded-full bg-red-400" aria-hidden="true" />
          Kill Switch
        </button>
      ) : (
        <div className="flex shrink-0 items-center gap-1.5">
          <span
            className="inline-flex items-center gap-1.5 rounded-lg border border-red-400/60 bg-red-500/25 px-2.5 py-2 text-[0.68rem] font-bold uppercase tracking-wider text-red-100"
            role="status"
          >
            <span className="h-2 w-2 animate-pulse rounded-full bg-red-400" aria-hidden="true" />
            Kill Switch (L0)
          </span>
          <button
            type="button"
            onClick={onRearm}
            className="rounded-lg border border-white/15 bg-black/25 px-2.5 py-2 text-[0.68rem] font-semibold text-slate-300 transition hover:border-white/25 hover:bg-white/[0.06] hover:text-white"
            title="Re-arm the platform and unlock the autonomy slider"
          >
            Re-arm
          </button>
        </div>
      )}
    </div>
  );
}
