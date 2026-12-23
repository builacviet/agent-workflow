export type KanbanColumnId =
  | 'DRAFT'
  | 'QUEUED'
  | 'AWAITING'
  | 'BLOCKED'
  | 'IN_REVIEW'
  | 'APPROVED'
  | 'MERGED';

export interface KanbanColumnDef {
  id: KanbanColumnId;
  label: string;
  dotColor: string;
}

export const KANBAN_COLUMNS: KanbanColumnDef[] = [
  { id: 'DRAFT', label: 'DRAFT', dotColor: 'bg-gray-400' },
  { id: 'QUEUED', label: 'QUEUED', dotColor: 'bg-blue-500' },
  { id: 'AWAITING', label: 'AWAITING', dotColor: 'bg-amber-500' },
  { id: 'BLOCKED', label: 'BLOCKED', dotColor: 'bg-red-500' },
  { id: 'IN_REVIEW', label: 'IN_REVIEW', dotColor: 'bg-amber-500' },
  { id: 'APPROVED', label: 'APPROVED', dotColor: 'bg-teal-500' },
  { id: 'MERGED', label: 'MERGED', dotColor: 'bg-emerald-500' },
];

export function mapStatusToColumn(status: string): KanbanColumnId | null {
  const normalized = status.toUpperCase();
  if (normalized === 'CANCELLED') return null;
  if (normalized === 'DRAFT') return 'DRAFT';
  if (normalized === 'QUEUED') return 'QUEUED';
  if (
    normalized === 'BLOCKED' ||
    normalized === 'PRE_PUBLISH_BLOCKED' ||
    normalized === 'ESCALATED'
  ) {
    return 'BLOCKED';
  }
  if (normalized === 'IN_REVIEW' || normalized === 'REVIEWING') {
    return 'IN_REVIEW';
  }
  if (normalized === 'APPROVED') {
    return 'APPROVED';
  }
  if (normalized === 'MERGED') {
    return 'MERGED';
  }
  return 'AWAITING';
}

export function isBlockedStatus(status: string): boolean {
  const normalized = status.toUpperCase();
  return (
    normalized === 'BLOCKED' ||
    normalized === 'PRE_PUBLISH_BLOCKED' ||
    normalized === 'ESCALATED'
  );
}

export interface StatusStyle {
  badgeBg: string;
  badgeText: string;
  badgeBorder: string;
  dotColor: string;
}

export function getStatusStyle(status: string): StatusStyle {
  const normalized = status.toUpperCase();
  if (normalized === 'MERGED' || normalized === 'APPROVED') {
    return {
      badgeBg: 'bg-emerald-50',
      badgeText: 'text-emerald-700',
      badgeBorder: 'border-emerald-200',
      dotColor: 'bg-emerald-500',
    };
  }
  if (
    normalized === 'BLOCKED' ||
    normalized === 'PRE_PUBLISH_BLOCKED' ||
    normalized === 'ESCALATED' ||
    normalized === 'ERROR' ||
    normalized === 'CANCELLED'
  ) {
    return {
      badgeBg: 'bg-red-50',
      badgeText: 'text-red-700',
      badgeBorder: 'border-red-200',
      dotColor: 'bg-red-500',
    };
  }
  if (normalized === 'QUEUED') {
    return {
      badgeBg: 'bg-blue-50',
      badgeText: 'text-blue-700',
      badgeBorder: 'border-blue-200',
      dotColor: 'bg-blue-500',
    };
  }
  if (normalized === 'DRAFT') {
    return {
      badgeBg: 'bg-gray-100',
      badgeText: 'text-gray-700',
      badgeBorder: 'border-gray-200',
      dotColor: 'bg-gray-400',
    };
  }
  // IN_REVIEW, AWAITING_HANDOFF, AWAITING_REVIEW, AWAITING_CI, etc.
  return {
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
