import { LoaderCircle } from 'lucide-react';

export function AnalysisSkeleton() {
  return (
    <div aria-live="polite" aria-busy="true">
      <div className="mb-4 flex items-center gap-2 text-xs font-medium text-emerald-300" role="status">
        <LoaderCircle aria-hidden="true" className="h-4 w-4 animate-spin" />
        Correlating telemetry, change evidence, and safety policy…
      </div>
      <div className="grid gap-4 xl:grid-cols-2">
        {[0, 1].map((item) => (
          <div key={item} className="panel p-6">
            <div className="skeleton h-3 w-28 rounded" />
            <div className="skeleton mt-4 h-5 w-44 rounded" />
            <div className="skeleton mt-8 h-10 w-36 rounded" />
            <div className="skeleton mt-6 h-2.5 w-full rounded-full" />
            <div className="skeleton mt-6 h-20 w-full rounded-xl" />
          </div>
        ))}
      </div>
      <div className="panel mt-4 p-6">
        <div className="skeleton h-3 w-28 rounded" />
        <div className="skeleton mt-4 h-5 w-44 rounded" />
        <div className="mt-6 grid gap-3 sm:grid-cols-2">
          <div className="skeleton h-20 rounded-xl" />
          <div className="skeleton h-20 rounded-xl" />
        </div>
        <div className="skeleton mt-4 h-28 rounded-xl" />
      </div>
    </div>
  );
}
