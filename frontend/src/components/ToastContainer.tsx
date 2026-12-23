import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react';
import type { TaskToastEvent } from '../types/api';

export interface ToastItem {
  id: string;
  event: TaskToastEvent;
}

interface ToastContainerProps {
  toasts: ToastItem[];
  onDismiss: (id: string) => void;
  onOpenTask: (taskId: string) => void;
}

export function ToastContainer({
  toasts,
  onDismiss,
  onOpenTask,
}: ToastContainerProps) {
  if (toasts.length === 0) return null;

  return (
    <div className="fixed bottom-4 right-4 z-40 flex w-80 flex-col gap-2">
      {toasts.slice(-3).map(({ id, event }) => {
        const level = event.toast.level;
        const Icon =
          level === 'error'
            ? AlertCircle
            : level === 'success'
              ? CheckCircle2
              : Info;
        const iconColor =
          level === 'error'
            ? 'text-red-600'
            : level === 'success'
              ? 'text-emerald-600'
              : 'text-blue-600';

        return (
          <div
            key={id}
            className="flex items-start gap-2.5 rounded-lg border border-[#E5E7EB] bg-white p-3 shadow-sm transition-colors hover:border-gray-300"
          >
            <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${iconColor}`} />
            <button
              type="button"
              onClick={() => {
                onOpenTask(event.task_id);
                onDismiss(id);
              }}
              className="min-w-0 flex-1 text-left"
            >
              <div className="truncate text-xs font-semibold text-[#111827]">
                {event.toast.title}
              </div>
              <div className="mt-0.5 truncate text-xs text-[#6B7280]">
                {event.toast.message}
              </div>
            </button>
            <button
              type="button"
              onClick={() => onDismiss(id)}
              aria-label="Dismiss notification"
              className="rounded p-0.5 text-[#6B7280] hover:bg-[#F7F8FA] hover:text-[#111827]"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
