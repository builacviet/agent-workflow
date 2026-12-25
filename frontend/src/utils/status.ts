export type KanbanColumnId =
  | 'DRAFT'
  | 'QUEUED'
  | 'READY'
  | 'IN_PROGRESS'
  | 'IN_REVIEW'
  | 'APPROVED'
  | 'BLOCKED'
  | 'MERGED';

export interface KanbanColumnDef {
  id: KanbanColumnId;
  label: string;
  dotColor: string;
}

export const KANBAN_COLUMNS: KanbanColumnDef[] = [
  { id: 'DRAFT', label: 'DRAFT', dotColor: 'bg-gray-400' },
  { id: 'QUEUED', label: 'QUEUED', dotColor: 'bg-blue-500' },
  { id: 'READY', label: 'READY', dotColor: 'bg-sky-500' },
  { id: 'IN_PROGRESS', label: 'IN_PROGRESS', dotColor: 'bg-indigo-500' },
  { id: 'IN_REVIEW', label: 'IN_REVIEW', dotColor: 'bg-amber-500' },
  { id: 'APPROVED', label: 'APPROVED', dotColor: 'bg-teal-500' },
  { id: 'BLOCKED', label: 'BLOCKED', dotColor: 'bg-red-500' },
  { id: 'MERGED', label: 'MERGED', dotColor: 'bg-emerald-500' },
];

const STATUS_TO_COLUMN_MAP: Record<string, KanbanColumnId | null> = {
  CANCELLED: null,
  DRAFT: 'DRAFT',
  QUEUED: 'QUEUED',
  AWAITING_HANDOFF: 'READY',
  READY: 'READY',
  IN_PROGRESS: 'IN_PROGRESS',
  CHANGES_REQUESTED: 'IN_PROGRESS',
  READY_IN_REVIEW: 'IN_REVIEW',
  IN_REVIEW: 'IN_REVIEW',
  REVIEWING: 'IN_REVIEW',
  APPROVED: 'APPROVED',
  BLOCKED: 'BLOCKED',
  PRE_PUBLISH_BLOCKED: 'BLOCKED',
  ESCALATED: 'BLOCKED',
  MERGED: 'MERGED',
};

export function mapStatusToColumn(status: string): KanbanColumnId | null {
  const normalized = status.trim().toUpperCase();
  if (normalized in STATUS_TO_COLUMN_MAP) {
    return STATUS_TO_COLUMN_MAP[normalized];
  }
  return 'READY';
}

export function isBlockedStatus(status: string): boolean {
  const normalized = status.trim().toUpperCase();
  return (
    normalized === 'BLOCKED' ||
    normalized === 'PRE_PUBLISH_BLOCKED' ||
    normalized === 'ESCALATED'
  );
}

export function canReopenTask(
  status: string,
  completedReviewRounds = 0,
  maxReviewRounds = 2,
): boolean {
  const normalized = status.trim().toUpperCase();
  if (normalized === 'BLOCKED' || normalized === 'PRE_PUBLISH_BLOCKED') {
    return true;
  }
  if (normalized === 'ESCALATED') {
    return completedReviewRounds < maxReviewRounds;
  }
  return false;
}

export interface StatusStyle {
  label: string;
  badgeBg: string;
  badgeText: string;
  badgeBorder: string;
  dotColor: string;
}

export function getStatusStyle(status: string): StatusStyle {
  const normalized = status.trim().toUpperCase();
  const label = normalized || status;

  if (normalized === 'MERGED') {
    return {
      label,
      badgeBg: 'bg-emerald-50',
      badgeText: 'text-emerald-700',
      badgeBorder: 'border-emerald-200',
      dotColor: 'bg-emerald-500',
    };
  }
  if (normalized === 'APPROVED') {
    return {
      label,
      badgeBg: 'bg-teal-50',
      badgeText: 'text-teal-700',
      badgeBorder: 'border-teal-200',
      dotColor: 'bg-teal-500',
    };
  }
  if (normalized === 'ESCALATED') {
    return {
      label,
      badgeBg: 'bg-orange-50',
      badgeText: 'text-orange-700',
      badgeBorder: 'border-orange-200',
      dotColor: 'bg-orange-500',
    };
  }
  if (
    normalized === 'BLOCKED' ||
    normalized === 'PRE_PUBLISH_BLOCKED' ||
    normalized === 'ERROR' ||
    normalized === 'CANCELLED'
  ) {
    return {
      label,
      badgeBg: 'bg-red-50',
      badgeText: 'text-red-700',
      badgeBorder: 'border-red-200',
      dotColor: 'bg-red-500',
    };
  }
  if (normalized === 'IN_PROGRESS') {
    return {
      label,
      badgeBg: 'bg-indigo-50',
      badgeText: 'text-indigo-700',
      badgeBorder: 'border-indigo-200',
      dotColor: 'bg-indigo-500',
    };
  }
  if (normalized === 'READY' || normalized === 'AWAITING_HANDOFF') {
    return {
      label,
      badgeBg: 'bg-sky-50',
      badgeText: 'text-sky-700',
      badgeBorder: 'border-sky-200',
      dotColor: 'bg-sky-500',
    };
  }
  if (normalized === 'QUEUED') {
    return {
      label,
      badgeBg: 'bg-blue-50',
      badgeText: 'text-blue-700',
      badgeBorder: 'border-blue-200',
      dotColor: 'bg-blue-500',
    };
  }
  if (normalized === 'DRAFT') {
    return {
      label,
      badgeBg: 'bg-gray-100',
      badgeText: 'text-gray-700',
      badgeBorder: 'border-gray-200',
      dotColor: 'bg-gray-400',
    };
  }
  // IN_REVIEW, READY_IN_REVIEW, CHANGES_REQUESTED, REVIEWING, etc.
  return {
    label,
    badgeBg: 'bg-amber-50',
    badgeText: 'text-amber-700',
    badgeBorder: 'border-amber-200',
    dotColor: 'bg-amber-500',
  };
}

export function shortSha(sha: string | null | undefined): string {
  if (!sha) return '—';
  return sha.slice(0, 7);
}

export function formatTimestamp(epochSeconds: number | null | undefined): string {
  if (!epochSeconds) return '—';
  const date = new Date(epochSeconds * 1000);
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}
