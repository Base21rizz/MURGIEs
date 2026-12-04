import { useCallback, useEffect, useMemo, useState } from 'react';
import { Activity, ChevronRight, Leaf, ShieldCheck } from 'lucide-react';
import { opsApi } from './services/opsApi';
import type { HistoryEntry, IncidentResult, ScenarioSummary } from './services/opsApi';
import { AnalysisSkeleton } from './components/AnalysisSkeleton';
import { CustomerHealthCard } from './components/CustomerHealthCard';
import { EmptyState } from './components/EmptyState';
import { ErrorBanner } from './components/ErrorBanner';
import { HistoryPanel } from './components/HistoryPanel';
import { ModePill } from './components/ModePill';
import { RootCauseCard } from './components/RootCauseCard';
import { SafetyGateCard } from './components/SafetyGateCard';
import { SardarSummaryCard } from './components/SardarSummaryCard';
import { ScenarioList } from './components/ScenarioList';

interface PageError {
  message: string;
  source: 'scenarios' | 'run';
}

function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  if (typeof error === 'string' && error) return error;
  return 'An unexpected error occurred. Check the API connection and try again; offline demo data may still be available.';
}

export default function App() {
  const [scenarios, setScenarios] = useState<ScenarioSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [result, setResult] = useState<IncidentResult | null>(null);
  const [history, setHistory] = useState<HistoryEntry[]>([]);
  const [scenarioLoading, setScenarioLoading] = useState(true);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [demoMode, setDemoMode] = useState<boolean | null>(null);
  const [pageError, setPageError] = useState<PageError | null>(null);
  const [historyError, setHistoryError] = useState<string | null>(null);

  const loadScenarios = useCallback(async () => {
    setScenarioLoading(true);
    setPageError(null);
    try {
      const items = await opsApi.listScenarios();
      setScenarios(items);
      setSelectedId((current) =>
        current && items.some((item) => item.id === current) ? current : items[0]?.id ?? null,
      );
    } catch (error) {
      setPageError({ message: errorMessage(error), source: 'scenarios' });
    } finally {
      setDemoMode(opsApi.isDemoMode());
      setScenarioLoading(false);
    }
  }, []);

  const refreshHistory = useCallback(async () => {
    setHistoryLoading(true);
    setHistoryError(null);
    try {
      setHistory(await opsApi.getHistory());
    } catch (error) {
      setHistoryError(errorMessage(error));
    } finally {
      setDemoMode(opsApi.isDemoMode());
      setHistoryLoading(false);
    }
  }, []);

  useEffect(() => {
    void Promise.all([loadScenarios(), refreshHistory()]);
  }, [loadScenarios, refreshHistory]);

  const runAnalysis = useCallback(async () => {
    if (!selectedId || running) return;
    setRunning(true);
    setResult(null);
    setPageError(null);
    try {
      const nextResult = await opsApi.runScenario(selectedId);
      setResult(nextResult);
      await refreshHistory();
    } catch (error) {
      setPageError({ message: errorMessage(error), source: 'run' });
    } finally {
      setDemoMode(opsApi.isDemoMode());
      setRunning(false);
    }
  }, [refreshHistory, running, selectedId]);

  const currentScenario = useMemo(
    () => scenarios.find((scenario) => scenario.id === selectedId),
    [scenarios, selectedId],
  );

  const selectScenario = (id: string) => {
    setSelectedId(id);
    setResult(null);
    setPageError(null);
  };

  const inspectHistory = (entry: HistoryEntry) => {
    setResult(entry);
    setSelectedId(entry.scenario_id);
    setPageError(null);
    document.getElementById('analysis-workspace')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  return (
    <div className="app-grid min-h-screen">
      <div className="mx-auto grid w-full max-w-[1800px] gap-6 p-4 sm:p-6 lg:grid-cols-[19rem_minmax(0,1fr)]">
        <ScenarioList
          scenarios={scenarios}
          selectedId={selectedId}
          loading={scenarioLoading}
          running={running}
          onSelect={selectScenario}
          onRun={() => void runAnalysis()}
        />

        <main className="min-w-0">
          <header className="mb-6 flex flex-col gap-5 border-b border-slate-800/70 pb-6 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-3.5">
              <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl border border-emerald-400/20 bg-emerald-400/10 text-emerald-300 shadow-glow lg:hidden">
                <Leaf aria-hidden="true" className="h-5 w-5" />
              </div>
              <div>
                <div className="flex items-center gap-2 text-[0.65rem] font-semibold uppercase tracking-[0.18em] text-slate-500">
                  <span>Operations</span>
                  <ChevronRight aria-hidden="true" className="h-3 w-3" />
                  <span className="text-emerald-400/80">Incident intelligence</span>
                </div>
                <h1 className="mt-1.5 text-2xl font-semibold tracking-tight text-white sm:text-[1.7rem]">Command Center</h1>
                <p className="mt-1 text-xs leading-5 text-slate-500">Evidence-led incident analysis with human decision control.</p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="inline-flex items-center gap-2 rounded-full border border-slate-700/70 bg-slate-800/35 px-3 py-1.5 text-xs text-slate-400">
                <ShieldCheck aria-hidden="true" className="h-3.5 w-3.5 text-teal-400" />
                Human-in-the-loop
              </span>
              <ModePill demoMode={demoMode} />
            </div>
          </header>

          <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
            <div>
              <p className="eyebrow">Active workspace</p>
              <h2 className="mt-1.5 text-lg font-semibold text-slate-100">
                {currentScenario?.title ?? (selectedId ? `Scenario ${selectedId}` : 'Incident analysis')}
              </h2>
            </div>
            {selectedId && (
              <div className="flex items-center gap-2 rounded-lg border border-slate-800 bg-ink-900/50 px-3 py-1.5 text-xs text-slate-400">
                <Activity aria-hidden="true" className="h-3.5 w-3.5 text-emerald-400" />
                Scenario <span className="font-mono font-semibold text-slate-200">{selectedId}</span>
              </div>
            )}
          </div>

          {pageError && (
            <div className="mb-5">
              <ErrorBanner
                message={pageError.message}
                retryLabel={pageError.source === 'run' ? 'Retry analysis' : 'Retry connection'}
                onRetry={() => void (pageError.source === 'run' ? runAnalysis() : loadScenarios())}
                onDismiss={() => setPageError(null)}
              />
            </div>
          )}

          <div id="analysis-workspace" className="scroll-mt-6" aria-live="polite">
            {running ? (
              <AnalysisSkeleton />
            ) : result ? (
              <div key={`${result.scenario_id}-${'run_at' in result ? result.run_at : 'current'}`} className="animate-fade-up space-y-4">
                <div className="grid gap-4 xl:grid-cols-2">
                  <CustomerHealthCard result={result} />
                  <SafetyGateCard result={result} />
                </div>
                <RootCauseCard result={result} />
                <SardarSummaryCard result={result} />
              </div>
            ) : (
              <EmptyState scenarioTitle={currentScenario?.title} />
            )}
          </div>

          <div className="mt-6">
            <HistoryPanel
              entries={history}
              loading={historyLoading}
              error={historyError}
              onSelect={inspectHistory}
              onRefresh={() => void refreshHistory()}
            />
          </div>

          <footer className="flex flex-col gap-1.5 px-1 py-5 text-[0.65rem] leading-5 text-slate-600 sm:flex-row sm:items-center sm:justify-between">
            <span>Kolapata Pay · Operational decision support</span>
            <span>Incident timestamps are stored in UTC and displayed in BST (UTC+6).</span>
          </footer>
        </main>
      </div>
    </div>
  );
}
