import { Cloud, CloudOff, LoaderCircle } from 'lucide-react';

interface ModePillProps {
  demoMode: boolean | null;
}

export function ModePill({ demoMode }: ModePillProps) {
  if (demoMode === null) {
    return (
      <span className="inline-flex items-center gap-2 rounded-full border border-slate-700 bg-slate-800/50 px-3 py-1.5 text-xs font-medium text-slate-400">
        <LoaderCircle aria-hidden="true" className="h-3.5 w-3.5 animate-spin" />
        Checking connection
      </span>
    );
  }

  const Icon = demoMode ? CloudOff : Cloud;
  return (
    <span
      className={`inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs font-medium ${
        demoMode
          ? 'border-amber-400/25 bg-amber-400/10 text-amber-200'
          : 'border-emerald-400/25 bg-emerald-400/10 text-emerald-300'
      }`}
      title={demoMode ? 'Using bundled offline scenario data' : 'Connected to the operations API'}
    >
      <Icon aria-hidden="true" className="h-3.5 w-3.5" />
      {demoMode ? 'Demo Mode (Offline)' : 'Live API'}
      <span className={`h-1.5 w-1.5 rounded-full ${demoMode ? 'bg-amber-300' : 'bg-emerald-300'}`} />
    </span>
  );
}
