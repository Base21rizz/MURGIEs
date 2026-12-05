import type { IncidentStatus } from '../services/opsApi';

type BadgeSize = 'sm' | 'lg';

const statusConfig: Record<IncidentStatus, { label: string }> = {
  HEALTHY: { label: 'Healthy' },
  RESOLVED: { label: 'Resolved' },
  HOLD_FOR_HUMAN_APPROVAL: { label: 'Approval required' },
  ESCALATE_TO_HUMAN: { label: 'Escalated to human' },
  NEEDS_REVIEW: { label: 'Needs review' },
  NO_DATA: { label: 'No data' },
};

interface StatusBadgeProps {
  status: IncidentStatus;
  size?: BadgeSize;
}

export function StatusBadge({ status, size = 'sm' }: StatusBadgeProps) {
  const config = statusConfig[status];

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/[0.05] font-semibold text-slate-300 ${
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
