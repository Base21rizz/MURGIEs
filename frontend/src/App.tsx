import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ChevronDown,
  LoaderCircle,
  Play,
} from 'lucide-react';
import { opsApi } from './services/opsApi';
import { armAudio, playTangleSound } from './services/alarmSounds';
import type { AutonomyLevel, HistoryEntry, IncidentResult, ScenarioSummary } from './services/opsApi';
import { AnalysisSkeleton } from './components/AnalysisSkeleton';
import { AutonomyControl, KillSwitchButton } from './components/AutonomyControl';
import { CardCarousel } from './components/CardCarousel';
import { ChromeRibbonsCanvas } from './components/ChromeRibbonsCanvas';
import type { RibbonVisualState } from './components/ChromeRibbonsCanvas';
import { CustomerHealthCard } from './components/CustomerHealthCard';
import { normalizeSli } from './components/format';
import { ErrorBanner } from './components/ErrorBanner';
import { HistoryPanel } from './components/HistoryPanel';
import { RootCauseCard } from './components/RootCauseCard';
import { SafetyGateCard } from './components/SafetyGateCard';
import { ScenarioBuilder } from './components/ScenarioBuilder';
import { SardarSummaryCard } from './components/SardarSummaryCard';

interface PageError {
  message: string;
  source: 'scenarios' | 'run';
}

interface ExclusionMetric {
  count: number | null;
  rawTotal: number | null;
  rawSli: number | null;
  filteredSli: number | null;
  note?: string;
}

/** Ambient state-driven backdrop glow behind the HUD (pure black in normal, tinted per state). */
const AMBIENT_BACKDROP: Record<RibbonVisualState, { background: string; opacity: number }> = {
  normal: {
    background: 'radial-gradient(circle at 50% 50%, rgba(255,255,255,0.0), rgba(0,0,0,0))',
    opacity: 0,
  },
  incident: {
    background: 'radial-gradient(circle at 50% 50%, rgba(217, 119, 6, 0.16) 0%, rgba(0, 0, 0, 0) 68%)',
    opacity: 1,
  },
  resolved: {
    background: 'radial-gradient(circle at 50% 50%, rgba(16, 185, 129, 0.14) 0%, rgba(0, 0, 0, 0) 65%)',
    opacity: 1,
  },
  hazard: {
    background: 'radial-gradient(circle at 50% 50%, rgba(220, 38, 38, 0.36) 0%, rgba(127, 29, 29, 0.22) 48%, rgba(15, 0, 0, 0.92) 100%)',
    opacity: 1,
  },
};

const incidentStatuses = new Set([
  'DETECTED',
  'ATTRIBUTING',
  'ATTRIBUTED',
  'PLANNING',
  'EXECUTING',
  'AWAITING_APPROVAL',
  'HOLD_FOR_HUMAN_APPROVAL',
]);
const hazardStatuses = new Set(['ESCALATED', 'FAILED', 'REFUSED', 'NEEDS_REVIEW', 'ESCALATE_TO_HUMAN']);

function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  if (typeof error === 'string' && error) return error;
  return 'An unexpected error occurred. Check the API connection and try again; offline demo data may still be available.';
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function numberAt(record: Record<string, unknown> | null, key: string): number | null {
  const value = record?.[key];
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function percent(value: number, digits = 2): string {
  return `${value.toFixed(digits).replace(/\.?0+$/, '')}%`;
}

function metricValue(value: number | null, formatter: (value: number) => string = String): string {
  return value === null ? '—' : formatter(value);
}

function getVisualState(result: IncidentResult | null, running: boolean): RibbonVisualState {
  if (running) return 'incident';
  if (!result) return 'normal';
  const status = String(result.status).toUpperCase();
  if (status === 'HEALTHY') return 'normal';
  if (status === 'RESOLVED') return 'resolved';
  if (hazardStatuses.has(status)) return 'hazard';
  if (incidentStatuses.has(status)) return 'incident';
  return 'incident';
}

function deriveExclusions(result: IncidentResult): Record<'canary' | 'mesh' | 'retries', ExclusionMetric> {
  const evidence = asRecord(result.evidence);
  const stable = asRecord(evidence?.stable);
  const canary = asRecord(evidence?.canary);
  const attempts = asRecord(evidence?.attempts);
  const sli = result.real_customer_sli === null ? null : normalizeSli(result.real_customer_sli);

  const canaryCount = numberAt(canary, 'failed_requests') ?? numberAt(canary, 'errors');
  const stableTotal = numberAt(stable, 'total');
  const stableErrors = numberAt(stable, 'errors');
  const canaryRawTotal = canaryCount !== null && stableTotal !== null ? canaryCount + stableTotal : null;
  const canaryRawErrors = canaryCount !== null && stableErrors !== null ? canaryCount + stableErrors : null;

  const meshCount = numberAt(evidence, 'mesh_rejected_excluded');
  const included = numberAt(evidence, 'included_requests');
  const customerErrors = numberAt(evidence, 'real_customer_errors');
  const meshRawTotal = meshCount !== null && included !== null ? meshCount + included : null;
  const meshRawErrors = meshCount !== null && customerErrors !== null ? meshCount + customerErrors : null;

  const attemptTotal = numberAt(attempts, 'total');
  const attemptErrors = numberAt(attempts, 'failed');
  const logicalRequests = numberAt(evidence, 'logical_requests');
  const retryCount = attemptTotal !== null && logicalRequests !== null ? Math.max(0, attemptTotal - logicalRequests) : null;

  return {
    canary: {
      count: canaryCount,
      rawTotal: canaryRawTotal,
      rawSli: canaryRawTotal && canaryRawErrors !== null ? (canaryRawTotal - canaryRawErrors) / canaryRawTotal * 100 : null,
      filteredSli: canaryCount !== null ? sli : null,
    },
    mesh: {
      count: meshCount,
      rawTotal: meshRawTotal,
      rawSli: meshRawTotal && meshRawErrors !== null ? (meshRawTotal - meshRawErrors) / meshRawTotal * 100 : null,
      filteredSli: meshCount !== null ? sli : null,
    },
    retries: {
      count: retryCount,
      rawTotal: attemptTotal,
      rawSli: attemptTotal && attemptErrors !== null ? (attemptTotal - attemptErrors) / attemptTotal * 100 : null,
      filteredSli: retryCount !== null ? sli : null,
      note: retryCount !== null ? 'Retry-attempt basis; filtered SLI uses logical requests.' : undefined,
    },
  };
}

function ExclusionRow({ label, metric }: { label: string; metric: ExclusionMetric }) {
  const population = metric.count !== null && metric.rawTotal
    ? metric.count / metric.rawTotal * 100
    : null;
  return (
    <div className="border-t border-white/[0.07] py-2.5 first:border-t-0 first:pt-0">
      <div className="flex items-center justify-between gap-3">
        <p className="text-xs font-medium text-slate-200">{label}</p>
        <p className="font-mono text-[0.68rem] text-slate-400">
          {metricValue(metric.count, (value) => value.toLocaleString())} filtered
        </p>
      </div>
      <div className="mt-1.5 grid grid-cols-3 gap-2 text-[0.64rem]">
        <div><span className="block text-slate-600">% / raw total</span><span className="mt-0.5 block font-mono text-slate-300">{metricValue(population, (value) => percent(value))}</span><span className="mt-0.5 block font-mono text-[0.58rem] text-slate-600">{metric.rawTotal === null ? 'Not provided' : `of ${metric.rawTotal.toLocaleString()}`}</span></div>
        <div><span className="block text-slate-600">Without excl.</span><span className="mt-0.5 block font-mono text-slate-300">{metricValue(metric.rawSli, (value) => percent(value, 3))}</span></div>
        <div><span className="block text-slate-600">With excl.</span><span className="mt-0.5 block font-mono text-slate-300">{metricValue(metric.filteredSli, (value) => percent(value, 4))}</span></div>
      </div>
      {metric.note && <p className="mt-1.5 text-[0.62rem] leading-4 text-amber-200/65">{metric.note}</p>}
    </div>
  );
}

function SloTelemetryCard({ result }: { result: IncidentResult }) {
  const target = normalizeSli(result.slo_target ?? 99.9);
  const sli = result.real_customer_sli === null ? null : normalizeSli(result.real_customer_sli);
  const directBurn = numberAt(asRecord(asRecord(result.evidence)?.stable), 'error_budget_burn')
    ?? numberAt(asRecord(result.evidence), 'error_budget_burn');
  const burn = directBurn ?? (sli === null || target >= 100 ? null : (100 - sli) / (100 - target));
  const budget = burn === null ? null : Math.min(100, Math.max(0, 100 - burn * 100));
  const illustrative = asRecord(result.evidence)?.demo_sli_is_illustrative === true;

  return (
    <section className="panel p-4" aria-labelledby="telemetry-title">
        <div className="flex items-center justify-between gap-3">
          <h2 id="telemetry-title" className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-200">SLO telemetry</h2>
          <span className="font-mono text-[0.62rem] text-slate-500">OBSERVED WINDOW</span>
        </div>
        {illustrative && <p className="mt-2 text-[0.62rem] leading-4 text-amber-200/70">Part II illustrative SLI/burn — not organizer ground truth.</p>}
        <div className="mt-4 grid grid-cols-2 gap-x-4 gap-y-4">
          <div><p className="telemetry-label">SLI</p><p className="telemetry-value">{metricValue(sli, (value) => percent(value, 4))}</p></div>
          <div><p className="telemetry-label">SLO target</p><p className="telemetry-value">{percent(target, 3)}</p></div>
          <div><p className="telemetry-label">Burn rate</p><p className={`telemetry-value ${burn !== null && burn > 1 ? 'text-amber-200' : ''}`}>{metricValue(burn, (value) => `${value.toFixed(value >= 10 ? 0 : 1)}×`)}</p></div>
          <div><p className="telemetry-label">Error budget remaining</p><p className="telemetry-value">{metricValue(budget, (value) => percent(value, 1))}</p></div>
        </div>
        <div className="mt-4 h-1.5 overflow-hidden rounded-full bg-white/[0.07]" role="progressbar" aria-label="Error budget remaining" aria-valuemin={0} aria-valuemax={100} aria-valuenow={budget ?? undefined}>
          <div className={`h-full rounded-full ${budget !== null && budget <= 0 ? 'bg-red-400' : 'bg-gradient-to-r from-cyan-400 to-emerald-300'}`} style={{ width: `${budget ?? 0}%` }} />
        </div>
        <p className="mt-2 text-[0.6rem] leading-4 text-slate-600">Observed-window estimate: clamp(100 − burn × 100).</p>
    </section>
  );
}

function ExclusionsCard({ result }: { result: IncidentResult }) {
  const exclusions = deriveExclusions(result);

  return (
      <section className="panel p-4" aria-labelledby="exclusions-title">
        <div className="mb-2">
          <h2 id="exclusions-title" className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-200">Exclusions breakdown</h2>
        </div>
        <ExclusionRow label="Canary" metric={exclusions.canary} />
        <ExclusionRow label="Mesh Rate-Limit 429" metric={exclusions.mesh} />
        <ExclusionRow label="Retries" metric={exclusions.retries} />
        <p className="mt-2 border-t border-white/[0.07] pt-2 text-[0.6rem] leading-4 text-slate-600">— Not provided by this result. No missing telemetry is inferred.</p>
      </section>
  );
}

function SlidePlaceholder({ title, hint }: { title: string; hint: string }) {
  return (
    <section className="panel flex flex-col items-center justify-center p-4 text-center">
      <p className="eyebrow">{title}</p>
      <p className="mt-2 max-w-md text-xs leading-5 text-slate-500">{hint}</p>
    </section>
  );
}

function GuardrailBadges({ result }: { result: IncidentResult }) {
  const evidence = asRecord(result.evidence);
  const status = String(result.status);
  const commit = result.root_cause?.commit;
  const gitCommit = Boolean(commit && !['NO_GIT_COMMIT', 'NOT_A_CONFIG_COMMIT', 'unknown'].includes(commit));
  const gitOps = gitCommit || Boolean(evidence?.controller || evidence?.gitops_sync_time || evidence?.revert_commit);
  const loopGuard = ['ESCALATE_TO_HUMAN', 'ESCALATED', 'FAILED'].includes(status)
    || evidence?.loop_stop === true
    || evidence?.repeat_revert_blocked === true;
  return (
    <div className="flex flex-wrap gap-1.5" aria-label="Applicable guardrails">
      {(status === 'HOLD_FOR_HUMAN_APPROVAL' || status === 'AWAITING_APPROVAL') && <span className="guardrail-badge">Human approval</span>}
      {gitOps && <span className="guardrail-badge">GitOps guarded</span>}
      {loopGuard && <span className="guardrail-badge">Loop stopped</span>}
      {evidence && <span className="guardrail-badge">{evidence.output_rejected ? 'Evidence output rejected' : 'Evidence checked'}</span>}
    </div>
  );
}

export default function App() {
  const [scenarios, setScenarios] = useState<ScenarioSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [result, setResult] = useState<IncidentResult | null>(null);
  const [history, setHistory] = useState<HistoryEntry[]>([]);
  const [scenarioLoading, setScenarioLoading] = useState(true);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [pageError, setPageError] = useState<PageError | null>(null);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [resolvedSettled, setResolvedSettled] = useState(false);
  // Autonomy & guardrail state: L0–L3 slider + Kill Switch (live + Demo Mode).
  const [autonomy, setAutonomy] = useState<AutonomyLevel>('L2');
  const [killSwitch, setKillSwitch] = useState(false);
  // Top-level tab: operations command center or the U2 scenario builder.
  const [view, setView] = useState<'ops' | 'builder'>('ops');

  const changeAutonomy = useCallback((level: AutonomyLevel) => {
    if (killSwitch) return; // slider locked while the Kill Switch is engaged
    setAutonomy(level);
    void opsApi.setAutonomyLevel(level).catch(() => undefined);
  }, [killSwitch]);

  const engageKillSwitch = useCallback(() => {
    setKillSwitch(true);
    setAutonomy('L0');
    playTangleSound('hazard');
    void opsApi.triggerKillSwitch().catch(() => undefined);
  }, []);

  const rearm = useCallback(() => {
    setKillSwitch(false);
    setAutonomy('L0'); // stays at L0 after re-arm; the operator chooses the next level
  }, []);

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
      setRunning(false);
    }
  }, [refreshHistory, running, selectedId]);

  const visualState = getVisualState(result, running);

  // Rope-tension alarm: fires when a tangle starts (entering incident) or escalates (hazard).
  const prevStateRef = useRef(visualState);
  useEffect(() => {
    const previous = prevStateRef.current;
    prevStateRef.current = visualState;
    if (visualState === previous) return;
    if (visualState === 'hazard' && previous !== 'hazard') playTangleSound('hazard');
    else if (visualState === 'incident' && previous !== 'incident') playTangleSound('incident');
  }, [visualState]);

  // Audio contexts only run after a user gesture — arm on the first interaction.
  useEffect(() => {
    window.addEventListener('pointerdown', armAudio, { once: true });
    window.addEventListener('keydown', armAudio, { once: true });
    return () => {
      window.removeEventListener('pointerdown', armAudio);
      window.removeEventListener('keydown', armAudio);
    };
  }, []);

  // After the resolved hold period (2s), settle the ambient emerald glow back to pure chrome.
  useEffect(() => {
    if (visualState !== 'resolved') {
      setResolvedSettled(false);
      return;
    }
    const timer = window.setTimeout(() => setResolvedSettled(true), 2000);
    return () => window.clearTimeout(timer);
  }, [visualState]);
  const ambient = resolvedSettled && visualState === 'resolved' ? AMBIENT_BACKDROP.normal : AMBIENT_BACKDROP[visualState];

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
    <div className="ops-shell min-h-screen" data-state={visualState}>
      <div
        className="ambient-overlay pointer-events-none fixed inset-0 z-[1]"
        style={{ background: ambient.background, opacity: ambient.opacity }}
        aria-hidden="true"
      />
      <div className="viewport-grid pointer-events-none fixed inset-0 z-[1]" aria-hidden="true" />
      {visualState === 'hazard' && <div className="hazard-vignette pointer-events-none fixed inset-0 z-[2]" aria-hidden="true" />}

      <div className="relative z-10 flex min-h-screen flex-col">
          <header className="sticky top-0 z-40 px-3 pt-3 sm:px-5 sm:pt-4">
            <div className="mx-auto flex max-w-[1920px] flex-wrap items-center gap-2.5 xl:flex-nowrap">
              <div className="flex h-9 shrink-0 items-stretch rounded-lg border border-white/15 bg-[#0d131c] p-1" role="tablist" aria-label="Main views">
                <button type="button" role="tab" aria-selected={view === 'ops'} onClick={() => setView('ops')} className={`flex items-center justify-center rounded-md px-2.5 text-[0.65rem] font-bold transition ${view === 'ops' ? 'bg-cyan-300 text-[#061014] shadow-lg shadow-cyan-950/40' : 'text-slate-400 hover:text-white'}`}>
                  Main Dashboard
                </button>
                <span className="mx-0.5 w-px bg-white/10" aria-hidden="true" />
                <button type="button" role="tab" aria-selected={view === 'builder'} onClick={() => setView('builder')} className={`flex items-center justify-center rounded-md px-2.5 text-[0.65rem] font-bold transition ${view === 'builder' ? 'bg-cyan-300 text-[#061014] shadow-lg shadow-cyan-950/40' : 'text-slate-400 hover:text-white'}`}>
                  Custom Scenario Lab
                </button>
              </div>
              <AutonomyControl
                level={autonomy}
                onChange={changeAutonomy}
                killSwitch={killSwitch}
              />
              <div className="relative min-w-0 flex-1">
                <span className="sr-only">Select scenario</span>
                <select value={selectedId ?? ''} onChange={(event) => selectScenario(event.target.value)} disabled={scenarioLoading || !scenarios.length} className="h-9 w-full appearance-none rounded-lg border border-white/15 bg-[#0d131c] pl-2.5 pr-6 text-xs font-semibold text-slate-100 transition hover:border-white/25 hover:bg-[#141b26] disabled:opacity-50">
                  {!selectedId && <option value="">—</option>}
                  {scenarios.map((scenario) => <option key={scenario.id} value={scenario.id}>{scenario.id}: {scenario.title}</option>)}
                </select>
                <ChevronDown aria-hidden="true" className="pointer-events-none absolute right-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-500" />
              </div>
              <button type="button" onClick={() => void runAnalysis()} disabled={!selectedId || scenarioLoading || running || killSwitch} title={killSwitch ? 'Kill Switch engaged — re-arm to run incidents' : undefined} className="inline-flex h-9 shrink-0 items-center justify-center gap-2 rounded-lg bg-cyan-300 px-4 text-xs font-bold text-[#061014] shadow-lg shadow-cyan-950/30 transition hover:bg-cyan-200 disabled:cursor-not-allowed disabled:bg-slate-700 disabled:text-slate-400">
                {running ? <LoaderCircle aria-hidden="true" className="h-3.5 w-3.5 animate-spin" /> : <Play aria-hidden="true" className="h-3.5 w-3.5 fill-current" />}
                {running ? 'Analyzing…' : 'Run Incident'}
              </button>
              <KillSwitchButton killSwitch={killSwitch} onEngage={engageKillSwitch} onRearm={rearm} />
            </div>
          </header>

          <main id="analysis-workspace" className="mx-auto flex w-full max-w-[1920px] flex-1 scroll-mt-24 flex-col gap-4 px-3 pb-10 pt-4 sm:px-5" aria-live="polite">
            {pageError && <ErrorBanner message={pageError.message} retryLabel={pageError.source === 'run' ? 'Retry analysis' : 'Retry connection'} onRetry={() => void (pageError.source === 'run' ? runAnalysis() : loadScenarios())} onDismiss={() => setPageError(null)} />}

            {/* Both views stay mounted so in-progress lab work survives tab switches */}
            <div className={`flex-col gap-4 ${view === 'builder' ? 'hidden' : 'flex'}`}>
            {/* Top part — operational telemetry hero carousel */}            <CardCarousel
              eyebrow="Operational telemetry"
              slides={[
                { id: 'customer-sli', label: 'Real Customer SLI', hideTitle: true, content: running ? <AnalysisSkeleton /> : result ? <CustomerHealthCard result={result} /> : <SlidePlaceholder title="Real customer SLI" hint="Run an incident to populate customer health and real customer SLI evidence." /> },
                { id: 'slo-telemetry', label: 'SLO telemetry', content: running ? <AnalysisSkeleton /> : result ? <SloTelemetryCard result={result} /> : <SlidePlaceholder title="SLO telemetry" hint="Run an incident to compute live SLI, burn rate, and error budget." /> },
                { id: 'exclusions', label: 'Exclusions breakdown', content: running ? <AnalysisSkeleton /> : result ? <ExclusionsCard result={result} /> : <SlidePlaceholder title="Exclusions breakdown" hint="Run an incident to populate canary, mesh rate-limit, and retry exclusions." /> },
              ]}
            />

            {/* Middle part — signal topology, confined to its dedicated box */}
            <section className="ribbon-stage relative flex min-h-[45vh] flex-1 flex-col items-center justify-center gap-3 overflow-hidden rounded-xl border border-white/[0.06] bg-black/[0.06]" aria-label="Live incident ribbon visualization">
              <ChromeRibbonsCanvas state={visualState} />
              {(visualState === 'hazard' || killSwitch) && (
                <div className="relative z-10 flex w-full max-w-md items-center justify-center gap-2 rounded-xl border border-red-500/50 bg-red-600/20 px-3.5 py-2.5 shadow-2xl backdrop-blur-md" role="alert">
                  <span className="flex items-center gap-2 text-xs font-semibold tracking-wide text-red-100">
                    <span className="h-2.5 w-2.5 animate-ping rounded-full bg-red-500" />
                    KILL SWITCH ENGAGED (L0) • HUMAN TAKE OVER REQUIRED
                  </span>
                </div>
              )}
              {running && <div className="relative z-10 flex items-center gap-2 rounded-lg border border-amber-300/20 bg-[#0a0c10]/70 px-3 py-2 text-xs text-amber-100 backdrop-blur-md" role="status"><LoaderCircle aria-hidden="true" className="h-3.5 w-3.5 animate-spin" />Correlating live signals…</div>}
            </section>

            {/* Bottom part — incident decision support carousel */}
            <CardCarousel
              eyebrow="Decision support"
              slides={[
                { id: 'root-cause', label: 'Root cause attribution', content: result && !running ? <RootCauseCard result={result} /> : <SlidePlaceholder title="Root cause attribution" hint="Run an incident to attribute the leading change candidate with mechanism-based ranking." /> },
                { id: 'agent-summary', label: 'Agent summary', content: result && !running ? <SardarSummaryCard result={result} /> : <SlidePlaceholder title="Agent summary" hint="Run an incident to generate the bounded agent's verified narrative." /> },
                { id: 'safety-gate', label: 'Safety gate & guardrails', content: result && !running ? <div className="flex h-full flex-col gap-2"><div className="flex-1 [&>*]:h-full"><SafetyGateCard result={result} autonomyLevel={autonomy} killSwitch={killSwitch} /></div><GuardrailBadges result={result} /></div> : <SlidePlaceholder title="Safety gate" hint="Run an incident to see the decision boundary verdict and applicable guardrails." /> },
                { id: 'history', label: 'Incident history', content: <HistoryPanel entries={history} loading={historyLoading} error={historyError} onSelect={inspectHistory} onRefresh={() => void refreshHistory()} /> },
              ]}
            />
            </div>

            <div className={view === 'builder' ? 'flex flex-col gap-4' : 'hidden'}>
              <ScenarioBuilder scenarios={scenarios} onAnalyzed={setResult} onOpenDashboard={() => setView('ops')} />
            </div>
            </main>
        </div>
    </div>
  );
}
