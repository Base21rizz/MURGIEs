import { useMemo, useState } from 'react';
import { FlaskConical, Layers3, LoaderCircle, Play, Search, X } from 'lucide-react';
import type { ScenarioSummary } from '../services/opsApi';

interface ScenarioListProps {
  scenarios: ScenarioSummary[];
  selectedId: string | null;
  loading: boolean;
  running: boolean;
  onSelect: (id: string) => void;
  onRun: () => void;
}

export function ScenarioList({
  scenarios,
  selectedId,
  loading,
  running,
  onSelect,
  onRun,
}: ScenarioListProps) {
  const [query, setQuery] = useState('');
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return scenarios;
    return scenarios.filter((scenario) =>
      [scenario.id, scenario.title, scenario.description].some((value) =>
        value.toLowerCase().includes(needle),
      ),
    );
  }, [query, scenarios]);

  const groups = (['I', 'II'] as const).map((part) => ({
    part,
    scenarios: filtered.filter((scenario) => scenario.part === part),
  }));

  return (
    <aside className="flex min-h-0 flex-col gap-5 lg:sticky lg:top-6 lg:h-[calc(100vh-3rem)]" aria-label="Incident scenarios">
      <div className="flex items-center gap-3 px-1">
        <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-emerald-400/20 bg-emerald-400/10 text-emerald-300 shadow-glow">
          <Layers3 aria-hidden="true" className="h-5 w-5" />
        </div>
        <div>
          <p className="text-sm font-bold tracking-[0.16em] text-white">KOLAPATA PAY</p>
          <p className="mt-0.5 text-xs text-slate-500">Incident command center</p>
        </div>
      </div>

      <div className="panel flex min-h-0 flex-1 flex-col overflow-hidden">
        <div className="border-b border-slate-800/80 p-4">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-200">Scenario library</h2>
            <span className="rounded-md bg-slate-800/80 px-2 py-0.5 font-mono text-[0.65rem] text-slate-400">
              {scenarios.length}
            </span>
          </div>
          <label className="relative block">
            <span className="sr-only">Search scenarios</span>
            <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
            <input
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Search ID, title, symptom…"
              className="w-full rounded-xl border border-slate-700/70 bg-ink-950/60 py-2.5 pl-9 pr-9 text-xs text-slate-200 placeholder:text-slate-600 transition focus:border-emerald-400/50"
            />
            {query && (
              <button
                type="button"
                onClick={() => setQuery('')}
                className="absolute right-2 top-1/2 flex h-6 w-6 -translate-y-1/2 items-center justify-center rounded-md text-slate-500 hover:bg-slate-800 hover:text-slate-200"
                aria-label="Clear scenario search"
              >
                <X aria-hidden="true" className="h-3.5 w-3.5" />
              </button>
            )}
          </label>
        </div>

        <div className="scrollbar-subtle min-h-0 flex-1 overflow-y-auto p-3 max-lg:max-h-[28rem]">
          {loading ? (
            <div className="space-y-2" aria-label="Loading scenarios">
              {[0, 1, 2, 3, 4, 5].map((item) => (
                <div key={item} className="skeleton h-[4.6rem] rounded-xl" />
              ))}
            </div>
          ) : (
            <>
              {groups.map(({ part, scenarios: groupScenarios }) => (
                <section key={part} className="mb-4 last:mb-0" aria-labelledby={`part-${part}`}>
                  <div className="mb-2 flex items-center justify-between px-2">
                    <h3 id={`part-${part}`} className="eyebrow">Part {part}</h3>
                    <span className="text-[0.65rem] text-slate-600">{groupScenarios.length} scenarios</span>
                  </div>
                  <div className="space-y-1.5">
                    {groupScenarios.map((scenario) => {
                      const selected = scenario.id === selectedId;
                      return (
                        <button
                          key={scenario.id}
                          type="button"
                          onClick={() => onSelect(scenario.id)}
                          aria-pressed={selected}
                          className={`group w-full rounded-xl border p-3 text-left transition ${
                            selected
                              ? 'border-emerald-400/35 bg-emerald-400/[0.08] shadow-glow'
                              : 'border-transparent hover:border-slate-700/70 hover:bg-slate-800/45'
                          }`}
                        >
                          <span className="flex items-start gap-2.5">
                            <span className={`mt-0.5 rounded-md px-1.5 py-0.5 font-mono text-[0.65rem] font-bold ${selected ? 'bg-emerald-400/15 text-emerald-300' : 'bg-slate-800 text-slate-500 group-hover:text-slate-400'}`}>
                              {scenario.id}
                            </span>
                            <span className="min-w-0">
                              <span className={`block text-xs font-semibold leading-5 ${selected ? 'text-white' : 'text-slate-300'}`}>
                                {scenario.title}
                              </span>
                              <span className="mt-0.5 block text-[0.68rem] leading-4 text-slate-500 [display:-webkit-box] [-webkit-box-orient:vertical] [-webkit-line-clamp:2] overflow-hidden">
                                {scenario.description}
                              </span>
                            </span>
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </section>
              ))}
              {!loading && filtered.length === 0 && scenarios.length > 0 && (
                <div className="px-4 py-10 text-center">
                  <Search aria-hidden="true" className="mx-auto h-5 w-5 text-slate-600" />
                  <p className="mt-3 text-xs font-medium text-slate-400">No matching scenarios</p>
                  <p className="mt-1 text-[0.68rem] text-slate-600">Try a different ID, title, or symptom.</p>
                </div>
              )}
              {!loading && scenarios.length === 0 && (
                <p className="px-4 py-10 text-center text-xs leading-5 text-slate-500">
                  No scenarios are currently available.
                </p>
              )}
            </>
          )}
        </div>

        <div className="border-t border-slate-800/80 bg-ink-900/50 p-4">
          <button
            type="button"
            onClick={onRun}
            disabled={!selectedId || loading || running}
            className="flex w-full items-center justify-center gap-2 rounded-xl bg-emerald-400 px-4 py-3 text-sm font-bold text-ink-950 shadow-lg shadow-emerald-950/30 transition hover:bg-emerald-300 disabled:cursor-not-allowed disabled:bg-slate-700 disabled:text-slate-400 disabled:shadow-none"
          >
            {running ? (
              <LoaderCircle aria-hidden="true" className="h-4 w-4 animate-spin" />
            ) : (
              <Play aria-hidden="true" className="h-4 w-4 fill-current" />
            )}
            {running ? 'Analyzing incident…' : 'Run Incident Analysis'}
          </button>
          <p className="mt-2.5 flex items-center justify-center gap-1.5 text-center text-[0.65rem] text-slate-600">
            <FlaskConical aria-hidden="true" className="h-3 w-3" />
            Read-only analysis · no production changes
          </p>
        </div>
      </div>
    </aside>
  );
}
