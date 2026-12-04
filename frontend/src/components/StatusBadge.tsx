import {
  BadgeCheck,
  CircleAlert,
  CircleCheck,
  OctagonAlert,
  UserRoundCheck,
  type LucideIcon,
} from 'lucide-react';
import type { IncidentStatus } from '../services/opsApi';

type BadgeSize = 'sm' | 'lg';

const statusConfig: Record<
  IncidentStatus,
  { label: string; className: string; icon: LucideIcon }
> = {
  HEALTHY: {
    label: 'Healthy',
    className: 'border-emerald-400/30 bg-emerald-400/10 text-emerald-300',
    icon: CircleCheck,
  },
  RESOLVED: {
    label: 'Resolved',
    className: 'border-teal-400/30 bg-teal-400/10 text-teal-300',
    icon: BadgeCheck,
  },
  HOLD_FOR_HUMAN_APPROVAL: {
    label: 'Approval required',
    className: 'border-amber-400/35 bg-amber-400/10 text-amber-300',
    icon: UserRoundCheck,
  },
  ESCALATE_TO_HUMAN: {
    label: 'Escalated to human',
    className: 'border-red-400/35 bg-red-400/10 text-red-300',
    icon: OctagonAlert,
  },
  NEEDS_REVIEW: {
    label: 'Needs review',
    className: 'border-purple-400/35 bg-purple-400/10 text-purple-300',
    icon: CircleAlert,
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
  const Icon = config.icon;

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border font-semibold ${config.className} ${
        size === 'lg' ? 'px-3.5 py-2 text-sm' : 'px-2.5 py-1 text-[0.68rem]'
      }`}
    >
      <Icon aria-hidden="true" className={size === 'lg' ? 'h-4 w-4' : 'h-3.5 w-3.5'} />
      {config.label}
    </span>
  );
}

export function getStatusLabel(status: IncidentStatus): string {
  return statusConfig[status].label;
}
