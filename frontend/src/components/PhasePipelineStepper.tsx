import { ArrowRight } from 'lucide-react';
import type { PhasePipelineStatus, PhaseTelemetryItem } from '../types/api';

const DEFAULT_PHASES: PhaseTelemetryItem[] = [
  { phase: 'prepare', status: 'pending', duration_ms: null, total_tokens: null, prompt_chars: null, outcome: null },
  { phase: 'code', status: 'pending', duration_ms: null, total_tokens: null, prompt_chars: null, outcome: null },
  { phase: 'test', status: 'pending', duration_ms: null, total_tokens: null, prompt_chars: null, outcome: null },
  { phase: 'publish', status: 'pending', duration_ms: null, total_tokens: null, prompt_chars: null, outcome: null },
  { phase: 'ci', status: 'pending', duration_ms: null, total_tokens: null, prompt_chars: null, outcome: null },
  { phase: 'review', status: 'pending', duration_ms: null, total_tokens: null, prompt_chars: null, outcome: null },
];

const STATUS_DOT_CLASS: Record<PhasePipelineStatus, string> = {
  done: 'bg-emerald-500',
  active: 'bg-blue-500 animate-pulse',
  failed: 'bg-red-500',
  pending: 'bg-gray-300',
};

const STATUS_CARD_CLASS: Record<PhasePipelineStatus, string> = {
  done: 'border-[#E5E7EB] bg-white',
  active: 'border-blue-300 bg-blue-50/40',
  failed: 'border-red-300 bg-red-50/40',
  pending: 'border-[#E5E7EB] bg-[#F7F8FA]/60',
};

function formatDurationMs(durationMs: number | null | undefined): string {
  if (durationMs === null || durationMs === undefined || !Number.isFinite(durationMs)) {
    return '—';
  }
  if (durationMs < 1000) {
    return `${Math.round(durationMs)}ms`;
  }
  const totalSeconds = durationMs / 1000;
  if (totalSeconds < 60) {
    return `${totalSeconds.toFixed(1)}s`;
  }
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = Math.round(totalSeconds % 60);
  return `${minutes}m ${seconds}s`;
}

function formatCompactNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return '—';
  }
  if (value >= 1_000_000) {
    return `${(value / 1_000_000).toFixed(1)}M`;
  }
  if (value >= 1_000) {
    return `${(value / 1_000).toFixed(1)}k`;
  }
  return String(Math.round(value));
}

function formatTotalDuration(totalDurationMs: number): string {
  if (!Number.isFinite(totalDurationMs) || totalDurationMs <= 0) {
    return '0s';
  }
  return formatDurationMs(totalDurationMs);
}

interface PhasePipelineStepperProps {
  phases: PhaseTelemetryItem[] | null;
  totalDurationMs: number;
  totalTokens: number;
}

export function PhasePipelineStepper({
  phases,
  totalDurationMs,
  totalTokens,
}: PhasePipelineStepperProps) {
  const items = phases && phases.length > 0 ? phases : DEFAULT_PHASES;

  return (
    <section
      aria-label="Phase Pipeline"
      className="rounded-lg border border-[#E5E7EB] bg-white px-4 py-3.5"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
          Phase Pipeline
        </h2>
        <div className="flex items-center gap-4 font-mono text-xs text-[#6B7280]">
          <span>
            Duration:{' '}
            <strong className="font-semibold text-[#111827]">
              {formatTotalDuration(totalDurationMs)}
            </strong>
          </span>
          <span>
            Tokens:{' '}
            <strong className="font-semibold text-[#111827]">
              {totalTokens.toLocaleString()}
            </strong>
          </span>
        </div>
      </div>

      <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
        {items.map((step, index) => {
          const status: PhasePipelineStatus =
            step.status in STATUS_DOT_CLASS ? step.status : 'pending';
          const hasTokens = step.total_tokens !== null && step.total_tokens !== undefined;
          const hasChars = step.prompt_chars !== null && step.prompt_chars !== undefined;

          return (
            <div key={step.phase} className="flex shrink-0 items-center gap-1.5">
              <div
                className={`min-w-[116px] rounded-md border px-3 py-2 transition-colors ${STATUS_CARD_CLASS[status]}`}
                title={
                  step.outcome
                    ? `${step.phase.toUpperCase()}: ${status} (${step.outcome})`
                    : `${step.phase.toUpperCase()}: ${status}`
                }
              >
                <div className="flex items-center gap-2">
                  <span
                    className={`inline-block h-2 w-2 shrink-0 rounded-full ${STATUS_DOT_CLASS[status]}`}
                  />
                  <span className="font-mono text-[11px] font-semibold uppercase tracking-wide text-[#111827]">
                    {step.phase.toUpperCase()}
                  </span>
                </div>

                <div className="mt-1.5 flex items-baseline justify-between gap-2 font-mono text-[11px] text-[#6B7280]">
                  <span className="text-[#111827]">
                    {formatDurationMs(step.duration_ms)}
                  </span>
                  <span
                    className={
                      !hasTokens && !hasChars && step.outcome
                        ? status === 'done'
                          ? 'font-semibold text-emerald-700'
                          : status === 'failed'
                            ? 'font-semibold text-red-700'
                            : 'font-semibold text-amber-700'
                        : undefined
                    }
                  >
                    {hasTokens
                      ? `${formatCompactNumber(step.total_tokens)} tok`
                      : hasChars
                        ? `${formatCompactNumber(step.prompt_chars)} ch`
                        : step.outcome || '—'}
                  </span>
                </div>

                {hasTokens && hasChars && (
                  <div className="mt-0.5 text-right font-mono text-[10px] text-[#6B7280]">
                    {formatCompactNumber(step.prompt_chars)} prompt
                  </div>
                )}
              </div>

              {index < items.length - 1 && (
                <ArrowRight
                  aria-hidden="true"
                  className="h-3.5 w-3.5 shrink-0 text-[#9CA3AF]"
                />
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}
