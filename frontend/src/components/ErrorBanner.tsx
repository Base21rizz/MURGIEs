import { AlertTriangle, RefreshCw, X } from 'lucide-react';

interface ErrorBannerProps {
  message: string;
  onRetry: () => void;
  onDismiss: () => void;
  retryLabel?: string;
}

export function ErrorBanner({ message, onRetry, onDismiss, retryLabel = 'Try again' }: ErrorBannerProps) {
  return (
    <div className="flex flex-col gap-3 rounded-xl border border-red-400/25 bg-red-400/[0.07] px-4 py-3.5 text-red-100 shadow-panel sm:flex-row sm:items-center" role="alert">
      <div className="flex min-w-0 flex-1 items-start gap-3">
        <AlertTriangle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-red-300" />
        <div>
          <p className="text-xs font-semibold">The operation could not be completed</p>
          <p className="mt-1 break-words text-xs leading-5 text-red-200/70">{message}</p>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-2 max-sm:pl-7">
        <button type="button" onClick={onRetry} className="inline-flex items-center gap-1.5 rounded-lg border border-red-300/25 bg-red-300/10 px-3 py-1.5 text-xs font-semibold text-red-100 transition hover:bg-red-300/15">
          <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" />
          {retryLabel}
        </button>
        <button type="button" onClick={onDismiss} className="flex h-8 w-8 items-center justify-center rounded-lg text-red-200/60 transition hover:bg-red-300/10 hover:text-red-100" aria-label="Dismiss error">
          <X aria-hidden="true" className="h-4 w-4" />
        </button>
      </div>
    </div>
  );
}
