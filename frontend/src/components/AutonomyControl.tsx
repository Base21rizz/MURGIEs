import type { AutonomyLevel } from '../services/opsApi';

interface AutonomyControlProps {
  level: AutonomyLevel;
  onChange: (level: AutonomyLevel) => void;
  /** True while the Kill Switch is engaged: slider locked at L0 until Re-arm. */
  killSwitch: boolean;
}

interface LevelSpec {
  id: AutonomyLevel;
  name: string;
  explain: string;
}

const LEVELS: LevelSpec[] = [
  {
    id: 'L0',
    name: 'Observe',
    explain: 'Watch only / read-only; all automated actions blocked',
  },
  {
    id: 'L1',
    name: 'Suggest',
    explain: 'AI proposes diagnosis & Git revert PR; human executes',
  },
  {
    id: 'L2',
    name: 'Approval',
    explain: 'AI prepares fix and pauses for explicit named human approval',
  },
  {
    id: 'L3',
    name: 'Guardrailed',
    explain: 'Auto-executes safe, reversible single-route actions within code guardrails',
  },
];

/**
 * Autonomy & Guardrail Control: a 4-stop L0–L3 slider with a live one-line
 * explanation, plus a prominent red Kill Switch that snaps autonomy to L0,
 * locks the slider, and stays locked until "Re-arm" is clicked.
 */
export function AutonomyControl({ level, onChange, killSwitch }: AutonomyControlProps) {
  return (
    <div className="flex shrink-0 items-center" role="group" aria-label="Autonomy and guardrail control">
      {/* 4-stop slider: stops stretch the FULL track width; hover pops a glass tooltip */}
      <div
        className={`flex h-9 w-[15rem] shrink-0 items-stretch rounded-lg border border-white/15 bg-[#0d131c] p-1 transition-opacity ${killSwitch ? 'pointer-events-none opacity-40' : ''}`}
        aria-disabled={killSwitch}
      >
        {LEVELS.map((entry, index) => (
          <div key={entry.id} className="group/stop relative flex flex-1 items-stretch">
            <button
              type="button"
              onClick={() => onChange(entry.id)}
              aria-pressed={level === entry.id}
              aria-label={`${entry.id} — ${entry.name}: ${entry.explain}`}
              className={`flex w-full items-center justify-center rounded-md border font-mono text-[0.68rem] font-bold transition ${
                level === entry.id
                  ? 'border-cyan-200 bg-cyan-300 text-[#061014] shadow-lg shadow-cyan-950/40'
                  : 'border-transparent text-slate-400 hover:text-white'
              }`}
            >
              {entry.id}
            </button>
            {/* Glass tooltip popup on hover */}
            <span
              role="tooltip"
              className={`pointer-events-none absolute bottom-full z-[130] mb-2.5 w-max max-w-[15rem] rounded-lg border border-white/10 bg-[#0a0c10]/95 px-3 py-2 text-left text-[0.65rem] font-medium leading-4 text-slate-200 opacity-0 shadow-2xl backdrop-blur-xl transition-all duration-150 translate-y-1 group-hover/stop:translate-y-0 group-hover/stop:opacity-100 ${
                index === 0 ? 'left-0' : index === LEVELS.length - 1 ? 'right-0' : 'left-1/2 -translate-x-1/2 group-hover/stop:-translate-x-1/2'
              }`}
            >
              <span className={`block font-mono text-[0.68rem] font-bold ${level === entry.id ? 'text-cyan-300' : 'text-slate-100'}`}>
                {entry.id} — {entry.name}
              </span>
              <span className="mt-0.5 block text-slate-400">{entry.explain}</span>
              <span
                className={`absolute top-full h-2 w-2 rotate-45 border-b border-r border-white/10 bg-[#0a0c10]/95 ${
                  index === 0 ? 'left-4' : index === LEVELS.length - 1 ? 'right-4' : 'left-1/2 -ml-1'
                }`}
                aria-hidden="true"
              />
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

/**
 * The prominent red Kill Switch / Re-arm control, pinned at the far right of
 * the top HUD. Engaging snaps autonomy to L0 and locks the slider until re-armed.
 */
export function KillSwitchButton({ killSwitch, onEngage, onRearm }: { killSwitch: boolean; onEngage: () => void; onRearm: () => void }) {
  if (!killSwitch) {
    return (
      <button
        type="button"
        onClick={onEngage}
        className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg border border-red-300/40 bg-red-600 px-3 text-[0.68rem] font-bold uppercase tracking-wider text-white shadow-lg shadow-red-950/50 transition hover:bg-red-500"
        title="Halt all automated actions and snap autonomy to L0"
      >
        <span className="h-2 w-2 rounded-full bg-red-400" aria-hidden="true" />
        Kill Switch
      </button>
    );
  }
  return (
    <div className="flex shrink-0 items-center gap-1.5">
      <span
        className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-red-300/40 bg-red-600 px-2.5 text-[0.68rem] font-bold uppercase tracking-wider text-white shadow-lg shadow-red-950/50"
        role="status"
      >
        <span className="h-2 w-2 animate-pulse rounded-full bg-red-400" aria-hidden="true" />
        Kill Switch (L0)
      </span>
      <button
        type="button"
        onClick={onRearm}
        className="inline-flex h-9 items-center rounded-lg border border-white/15 bg-[#0d131c] px-2.5 text-[0.68rem] font-semibold text-slate-200 transition hover:border-white/25 hover:bg-[#141b26] hover:text-white"
        title="Re-arm the platform and unlock the autonomy slider"
      >
        Re-arm
      </button>
    </div>
  );
}
