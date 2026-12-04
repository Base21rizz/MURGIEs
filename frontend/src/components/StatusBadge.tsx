import type { IncidentStatus } from '../services/opsApi';

type BadgeSize = 'sm' | 'lg';

const statusConfig: Record<IncidentStatus, { label: string; className: string }> = {
  HEALTHY: {
    label: 'Healthy',
    className: 'border-emerald-400/30 bg-emerald-400/10 text-emerald-300',
  },
  RESOLVED: {
    label: 'Resolved',
    className: 'border-teal-400/30 bg-teal-400/10 text-teal-300',
  },
  HOLD_FOR_HUMAN_APPROVAL: {
    label: 'Approval required',
    className: 'border-amber-400/35 bg-amber-400/10 text-amber-300',
  },
  ESCALATE_TO_HUMAN: {
    label: 'Escalated to human',
    className: 'border-red-400/35 bg-red-400/10 text-red-300',
  },
  NEEDS_REVIEW: {
    label: 'Needs review',
    className: 'border-purple-400/35 bg-purple-400/10 text-purple-300',
  },
  NO_DATA: {
    label: 'No data',
    className: 'border-slate-600/50 bg-slate-700/25 text-slate-300',
    icon: CircleAlert,
  },
};

interface StatusBadgeProps {
  status: IncidentStatus;
  size?: BadgeSize;
}

export function StatusBadge({ status, size = 'sm' }: StatusBadgeProps) {
  const config = statusConfig[status];

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border font-semibold ${config.className} ${
        size === 'lg' ? 'px-3.5 py-2 text-sm' : 'px-2.5 py-1 text-[0.68rem]'
      }`}
    >
      {config.label}
    </span>
  );
}

export function getStatusLabel(status: IncidentStatus): string {
  return statusConfig[status].label;
}
