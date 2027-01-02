import { FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertOctagon,
  ArrowLeft,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Edit3,
  Play,
  RefreshCw,
  RotateCcw,
  Settings,
  Terminal,
  Trash2,
} from 'lucide-react';
import {
  authorizeTask,
  getTaskDetail,
  getTaskPhases,
  reopenTask,
  resumeTask,
  subscribeTaskLogs,
} from '../api/client';
import type { TaskDetail, TaskPhasesResponse } from '../types/api';
import {
  canReopenTask,
  formatTimestamp,
  isBlockedStatus,
  shortSha,
} from '../utils/status';
import { EditTaskModal } from './EditTaskModal';
import { PhasePipelineStepper } from './PhasePipelineStepper';
import { StatusBadge } from './StatusBadge';

interface TaskDetailViewProps {
  taskId: string;
  onBack: () => void;
  onTaskMutated: () => void;
  onNavigateAgents?: () => void;
}

type ResumeMode = 'resume_code' | 'retry_publish' | 'extra_review_round';

type RecommendedAction =
  | { kind: 'resume'; mode: ResumeMode; label: string }
  | { kind: 'reopen'; label: string }
  | { kind: 'agents'; label: string };

function getRecommendedAction(
  code: string,
  hasPriorHead: boolean,
): RecommendedAction {
  switch (code) {
    case 'PUBLISH_TRANSIENT_FAILED':
      return { kind: 'resume', mode: 'retry_publish', label: 'Retry Publish' };
    case 'REVIEW_ROUNDS_EXHAUSTED':
      return {
        kind: 'resume',
        mode: 'extra_review_round',
        label: 'Extra Review Round',
      };
    case 'DYNAMIC_AGENT_UNKNOWN':
    case 'PRE_LAUNCH_CONFIG_ERROR':
      return { kind: 'agents', label: 'Agents & Routing' };
    case 'ORPHAN_DISPATCH_EXPIRED':
    case 'HANDOFF_ONLY_OUTPUT':
      return { kind: 'reopen', label: 'Reopen Task' };
    case 'LOCAL_TEST_RETRY_EXHAUSTED':
      return hasPriorHead
        ? { kind: 'resume', mode: 'resume_code', label: 'Resume Code' }
        : { kind: 'reopen', label: 'Reopen Task' };
    default:
      return hasPriorHead
        ? { kind: 'resume', mode: 'resume_code', label: 'Resume Code' }
        : { kind: 'reopen', label: 'Reopen Task' };
  }
}

export function TaskDetailView({
  taskId,
  onBack,
  onTaskMutated,
  onNavigateAgents,
}: TaskDetailViewProps) {
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [phasesData, setPhasesData] = useState<TaskPhasesResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [actionError, setActionError] = useState('');
  const [actionSuccess, setActionSuccess] = useState('');
  const [showEditModal, setShowEditModal] = useState(false);

  // Reopen state
  const [showReopenForm, setShowReopenForm] = useState(false);
  const [reopenReason, setReopenReason] = useState('');
  const [reopening, setReopening] = useState(false);
  const [authorizing, setAuthorizing] = useState(false);
  const [showSmartResume, setShowSmartResume] = useState(false);
  const [resumeMode, setResumeMode] = useState<ResumeMode>('resume_code');
  const [resumeReason, setResumeReason] = useState('');
  const [resumePaths, setResumePaths] = useState('');
  const [resumePhases, setResumePhases] = useState('');
  const [ownerConfirmedProtected, setOwnerConfirmedProtected] = useState(false);
  const [ownerConfirmedExtraReview, setOwnerConfirmedExtraReview] = useState(false);
  const [resuming, setResuming] = useState(false);
  const [showRawDetail, setShowRawDetail] = useState(false);

  // Live logs SSE state
  const [logs, setLogs] = useState<string[]>([]);
  const [logConnected, setLogConnected] = useState(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const logEndRef = useRef<HTMLDivElement | null>(null);

  const loadDetail = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [data, phases] = await Promise.all([
        getTaskDetail(taskId),
        getTaskPhases(taskId).catch(() => null),
      ]);
      setTask(data);
      setPhasesData(phases);
    } catch (err) {
      setError((err as Error).message || 'Failed to load task detail.');
    } finally {
      setLoading(false);
    }
  }, [taskId]);

  useEffect(() => {
    setActionError('');
    setActionSuccess('');
    setShowReopenForm(false);
    setReopenReason('');
    setShowSmartResume(false);
    setShowRawDetail(false);
    void loadDetail();
  }, [taskId, loadDetail]);

  useEffect(() => {
    setLogs([]);
    const unsubscribe = subscribeTaskLogs(
      taskId,
      (entry) => {
        setLogs((prev) => [...prev.slice(-499), entry.line]);
      },
      setLogConnected,
    );
    return unsubscribe;
  }, [taskId]);

  useEffect(() => {
    if (autoScroll && logEndRef.current) {
      logEndRef.current.scrollIntoView({ behavior: 'smooth' });
    }
  }, [logs, autoScroll]);

  const handleReopenSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!reopenReason.trim()) {
      setActionError('A reopen reason is required.');
      return;
    }
    setActionError('');
    setActionSuccess('');
    setReopening(true);
    try {
      const reopened = await reopenTask(taskId, reopenReason.trim());
      setShowReopenForm(false);
      setReopenReason('');
      setActionSuccess(
        `Task ${taskId} reopened to ${reopened.status || 'DRAFT'}.`,
      );
      await loadDetail();
      onTaskMutated();
    } catch (err) {
      setActionError((err as Error).message || 'Failed to reopen task.');
    } finally {
      setReopening(false);
    }
  };

  const handleAuthorize = async () => {
    setActionError('');
    setActionSuccess('');
    setAuthorizing(true);
    try {
      await authorizeTask(taskId);
      await loadDetail();
      onTaskMutated();
    } catch (err) {
      setActionError((err as Error).message || 'Failed to authorize task.');
    } finally {
      setAuthorizing(false);
    }
  };

  const handleSmartResume = async (e: FormEvent) => {
    e.preventDefault();
    if (!resumeReason.trim()) {
      setActionError('A resume reason is required.');
      return;
    }
    setResuming(true);
    setActionError('');
    try {
      let phaseAssignments: Record<string, Record<string, string | null>> | undefined;
      if (resumePhases.trim()) {
        phaseAssignments = JSON.parse(resumePhases) as Record<string, Record<string, string | null>>;
      }
      const resumed = await resumeTask(taskId, {
        resume_mode: resumeMode,
        reason: resumeReason.trim(),
        add_allowed_write_paths: resumePaths.split(',').map((path) => path.trim()).filter(Boolean),
        owner_confirmed_protected_paths: ownerConfirmedProtected,
        owner_confirmed_extra_review: ownerConfirmedExtraReview,
        phase_assignments: phaseAssignments,
      });
      setShowSmartResume(false);
      setActionSuccess(`Task ${taskId} resumed to ${resumed.status}.`);
      await loadDetail();
      onTaskMutated();
    } catch (err) {
      setActionError((err as Error).message || 'Failed to resume task.');
    } finally {
      setResuming(false);
    }
  };

  if (loading && !task) {
    return (
      <div className="p-6 text-sm text-[#6B7280]">Loading task {taskId}...</div>
    );
  }

  if (error && !task) {
    return (
      <div className="p-6">
        <button
          type="button"
          onClick={onBack}
          className="inline-flex items-center gap-1.5 text-xs font-medium text-[#6B7280] hover:text-[#111827]"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to Kanban Board
        </button>
        <div className="mt-4 rounded-md border border-red-200 bg-red-50 p-4 text-sm text-red-700">
          {error}
        </div>
      </div>
    );
  }

  if (!task) return null;

  const isDraft = task.status === 'DRAFT';
  const isBlocked = isBlockedStatus(task.status);
  const canReopen = canReopenTask(
    task.status,
    task.completed_review_rounds,
    task.max_review_rounds,
  );
  const errorInfo = task.error_info ?? null;
  const hasPriorHead = Boolean(task.current_head_sha);
  const recommendedAction = errorInfo
    ? getRecommendedAction(errorInfo.code, hasPriorHead)
    : null;
  const rawDetailText =
    errorInfo?.raw_detail ||
    task.latest_dispatch?.detail ||
    'No sanitized dispatch detail recorded.';
  const ciVerdict = task.ci_summary?.verdict || 'PENDING';
  const canOpenExtraReview =
    task.status === 'ESCALATED' && !canReopen;

  const openSmartResumeMode = (mode: ResumeMode) => {
    setResumeMode(
      mode === 'resume_code' && !hasPriorHead ? 'retry_publish' : mode,
    );
    setShowReopenForm(false);
    setShowSmartResume(true);
    if (mode === 'extra_review_round') {
      setOwnerConfirmedExtraReview(false);
    }
  };

  const handleRecommendedAction = () => {
    if (!recommendedAction) return;
    if (recommendedAction.kind === 'resume') {
      openSmartResumeMode(recommendedAction.mode);
      return;
    }
    if (recommendedAction.kind === 'reopen') {
      setShowSmartResume(false);
      setShowReopenForm(true);
      return;
    }
    onNavigateAgents?.();
  };

  return (
    <div className="flex h-full flex-col overflow-y-auto">
      {/* Top Bar */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E5E7EB] bg-white px-6 py-3.5">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onBack}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1.5 text-xs font-medium text-[#6B7280] hover:bg-[#F7F8FA] hover:text-[#111827]"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Board</span>
          </button>
          <div>
            <div className="flex items-center gap-2.5">
              <span className="font-mono text-sm font-semibold text-[#111827]">
                {task.task_id}
              </span>
              <StatusBadge status={task.status} />
            </div>
            <h1 className="mt-0.5 text-sm font-medium text-[#111827]">
              {task.title}
            </h1>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void loadDetail()}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1.5 text-xs font-medium text-[#111827] hover:bg-[#F7F8FA]"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Refresh</span>
          </button>

          <button
            type="button"
            disabled={!isDraft}
            title={
              isDraft
                ? 'Edit DRAFT task contract'
                : 'Edit Task is only enabled when status is DRAFT'
            }
            onClick={() => setShowEditModal(true)}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-3 py-1.5 text-xs font-medium text-[#111827] hover:bg-[#F7F8FA] disabled:cursor-not-allowed disabled:opacity-45"
          >
            <Edit3 className="h-3.5 w-3.5" />
            <span>Edit Task</span>
          </button>

          {isDraft && (
            <button
              type="button"
              disabled={authorizing}
              onClick={handleAuthorize}
              className="inline-flex items-center gap-1.5 rounded-md bg-[#111827] px-3 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              <span>{authorizing ? 'Authorizing...' : 'Authorize'}</span>
            </button>
          )}
        </div>
      </header>

      <div className="space-y-5 p-6">
        <PhasePipelineStepper
          phases={phasesData?.phases ?? null}
          totalDurationMs={phasesData?.total_duration_ms ?? 0}
          totalTokens={phasesData?.total_tokens ?? 0}
        />

        {actionError && (
          <div className="rounded-md border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700">
            {actionError}
          </div>
        )}

        {actionSuccess && (
          <div className="flex items-center justify-between gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
            <div className="flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
              <span>{actionSuccess}</span>
            </div>
            <button
              type="button"
              onClick={() => setActionSuccess('')}
              className="text-[11px] font-medium text-emerald-700 hover:underline"
            >
              Dismiss
            </button>
          </div>
        )}

        {/* Error Callout Card when BLOCKED / PRE_PUBLISH_BLOCKED / ESCALATED */}
        {isBlocked && (
          <div className="rounded-lg border border-red-200 bg-red-50 p-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="flex min-w-0 flex-1 items-start gap-3">
                <AlertOctagon className="mt-0.5 h-5 w-5 shrink-0 text-red-600" />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    {errorInfo ? (
                      <>
                        <span className="inline-flex items-center rounded border border-red-300 bg-red-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-red-900">
                          {errorInfo.code}
                        </span>
                        <span className="rounded border border-red-200 bg-white px-2 py-0.5 text-[11px] font-medium uppercase tracking-wide text-red-700">
                          {errorInfo.category}
                        </span>
                      </>
                    ) : (
                      <span className="text-sm font-semibold text-red-900">
                        Execution Blocked ({task.status})
                      </span>
                    )}
                    {task.latest_dispatch && (
                      <span className="rounded border border-red-200 bg-white px-2 py-0.5 font-mono text-[11px] text-red-800">
                        {task.latest_dispatch.role} / {task.latest_dispatch.phase}
                        {task.latest_dispatch.round_number
                          ? ` · round ${task.latest_dispatch.round_number}`
                          : ''}
                      </span>
                    )}
                  </div>

                  {errorInfo ? (
                    <div className="mt-2 space-y-1">
                      <h2 className="text-sm font-semibold text-red-950">
                        {errorInfo.title}
                      </h2>
                      <p className="text-xs leading-relaxed text-red-900">
                        {errorInfo.description}
                      </p>
                      <p className="text-xs text-red-800">
                        <span className="font-semibold">Recommended:</span>{' '}
                        {errorInfo.recommended_action}
                      </p>
                    </div>
                  ) : (
                    <p className="mt-1.5 whitespace-pre-wrap font-mono text-xs text-red-800">
                      {rawDetailText}
                    </p>
                  )}

                  {errorInfo && (
                    <div className="mt-3">
                      <button
                        type="button"
                        onClick={() => setShowRawDetail((prev) => !prev)}
                        className="inline-flex items-center gap-1 text-xs font-medium text-red-800 hover:text-red-950 hover:underline"
                      >
                        {showRawDetail ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        <span>Raw detail</span>
                      </button>
                      {showRawDetail && (
                        <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-all rounded-md border border-red-200 bg-white p-2.5 font-mono text-[11px] text-red-900">
                          {rawDetailText}
                        </pre>
                      )}
                    </div>
                  )}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {recommendedAction &&
                  (recommendedAction.kind === 'agents'
                    ? Boolean(onNavigateAgents)
                    : recommendedAction.kind === 'resume'
                      ? canReopen ||
                        recommendedAction.mode === 'retry_publish' ||
                        recommendedAction.mode === 'extra_review_round'
                      : canReopen) && (
                    <button
                      type="button"
                      onClick={handleRecommendedAction}
                      className="inline-flex items-center gap-1.5 rounded-md bg-blue-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-800"
                    >
                      {recommendedAction.kind === 'agents' ? (
                        <Settings className="h-3.5 w-3.5" />
                      ) : recommendedAction.kind === 'reopen' ? (
                        <RotateCcw className="h-3.5 w-3.5" />
                      ) : (
                        <RefreshCw className="h-3.5 w-3.5" />
                      )}
                      <span>{recommendedAction.label}</span>
                    </button>
                  )}

                {canReopen &&
                  !showReopenForm &&
                  recommendedAction?.kind !== 'reopen' && (
                    <button
                      type="button"
                      onClick={() => {
                        setShowSmartResume(false);
                        setShowReopenForm(true);
                      }}
                      className="inline-flex items-center gap-1.5 rounded-md border border-red-300 bg-white px-3 py-1.5 text-xs font-medium text-red-700 hover:bg-red-100"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      <span>Reopen Task</span>
                    </button>
                  )}

                {canReopen &&
                  !showSmartResume &&
                  recommendedAction?.kind !== 'resume' &&
                  errorInfo?.code !== 'HANDOFF_ONLY_OUTPUT' &&
                  hasPriorHead && (
                    <button
                      type="button"
                      onClick={() =>
                        openSmartResumeMode(
                          hasPriorHead ? 'resume_code' : 'retry_publish',
                        )
                      }
                      className="inline-flex items-center gap-1.5 rounded-md border border-blue-300 bg-white px-3 py-1.5 text-xs font-medium text-blue-700 hover:bg-blue-50"
                    >
                      <RefreshCw className="h-3.5 w-3.5" /> Smart Resume
                    </button>
                  )}

                {!canReopen && !canOpenExtraReview && (
                  <span className="rounded border border-red-200 bg-white px-2.5 py-1 text-xs font-medium text-red-700">
                    Reopen unavailable ({task.completed_review_rounds}/
                    {task.max_review_rounds} review rounds exhausted)
                  </span>
                )}
              </div>
            </div>

            {canReopen && showReopenForm && (
              <form
                onSubmit={handleReopenSubmit}
                className="mt-3 flex flex-wrap items-center gap-2 border-t border-red-200 pt-3"
              >
                <input
                  type="text"
                  value={reopenReason}
                  onChange={(e) => setReopenReason(e.target.value)}
                  placeholder="Enter reason for reopening task..."
                  className="flex-1 rounded-md border border-red-200 bg-white px-3 py-1.5 text-xs text-[#111827] focus:border-red-500 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={reopening}
                  className="rounded-md bg-red-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-red-800 disabled:opacity-50"
                >
                  {reopening ? 'Reopening...' : 'Confirm Reopen'}
                </button>
                <button
                  type="button"
                  onClick={() => setShowReopenForm(false)}
                  className="rounded-md border border-red-200 bg-white px-3 py-1.5 text-xs font-medium text-[#6B7280] hover:bg-[#F7F8FA]"
                >
                  Cancel
                </button>
              </form>
            )}
            {(canReopen || canOpenExtraReview) && showSmartResume && (
              <form onSubmit={handleSmartResume} className="mt-3 grid gap-2 border-t border-red-200 pt-3 sm:grid-cols-2">
                <label className="text-xs text-[#374151]">Resume mode
                  <select value={resumeMode} onChange={(e) => setResumeMode(e.target.value as typeof resumeMode)} className="mt-1 w-full rounded border border-gray-300 bg-white p-2">
                    {hasPriorHead && (
                      <option value="resume_code">Resume code</option>
                    )}
                    <option value="retry_publish">Retry publish</option>
                    <option value="extra_review_round">Extra review round (Owner)</option>
                  </select>
                </label>
                {resumeMode === 'extra_review_round' && <label className="flex items-center gap-2 text-xs text-[#374151] sm:col-span-2">
                  <input type="checkbox" checked={ownerConfirmedExtraReview} onChange={(e) => setOwnerConfirmedExtraReview(e.target.checked)} />
                  I am the Owner and authorize one additional review round.
                </label>}
                <label className="text-xs text-[#374151]">Additional allowed paths, comma separated
                  <input value={resumePaths} onChange={(e) => setResumePaths(e.target.value)} className="mt-1 w-full rounded border border-gray-300 p-2" placeholder="src/feature, tests/unit/feature" />
                </label>
                <label className="text-xs text-[#374151] sm:col-span-2">Phase assignments (JSON, optional)
                  <textarea value={resumePhases} onChange={(e) => setResumePhases(e.target.value)} className="mt-1 w-full rounded border border-gray-300 p-2 font-mono" rows={3} placeholder='{"dev.code":{"agent":"codex"}}' />
                </label>
                <label className="text-xs text-[#374151] sm:col-span-2">Reason
                  <input value={resumeReason} onChange={(e) => setResumeReason(e.target.value)} className="mt-1 w-full rounded border border-gray-300 p-2" required maxLength={500} />
                </label>
                <label className="flex items-center gap-2 text-xs text-[#374151] sm:col-span-2">
                  <input type="checkbox" checked={ownerConfirmedProtected} onChange={(e) => setOwnerConfirmedProtected(e.target.checked)} />
                  I am the Owner and confirm any protected paths in this request.
                </label>
                <div className="flex gap-2 sm:col-span-2">
                  <button type="submit" disabled={resuming} className="rounded bg-blue-700 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50">{resuming ? 'Resuming...' : 'Confirm Smart Resume'}</button>
                  <button type="button" onClick={() => setShowSmartResume(false)} className="rounded border px-3 py-1.5 text-xs">Cancel</button>
                </div>
              </form>
            )}
          </div>
        )}

        {/* Main 2-column grid */}
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-3">
          {/* Left 2 cols: Description, Acceptance Criteria, DoD, Paths */}
          <div className="space-y-4 lg:col-span-2">
            <section className="rounded-lg border border-[#E5E7EB] bg-white p-4">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
                Description
              </h2>
              <p className="mt-2 whitespace-pre-wrap text-sm leading-relaxed text-[#111827]">
                {task.description}
              </p>
            </section>

            <section className="rounded-lg border border-[#E5E7EB] bg-white p-4">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
                Acceptance Criteria ({task.acceptance_criteria.length})
              </h2>
              <ul className="mt-2.5 space-y-2">
                {task.acceptance_criteria.map((ac, idx) => (
                  <li
                    key={idx}
                    className="flex items-start gap-2 rounded-md border border-[#E5E7EB] bg-[#F7F8FA] px-3 py-2 text-xs text-[#111827]"
                  >
                    <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#6B7280]" />
                    <span>{ac}</span>
                  </li>
                ))}
              </ul>

              <div className="mt-4 border-t border-[#E5E7EB] pt-3">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
                  Definition of Done
                </h3>
                <p className="mt-1.5 text-xs text-[#111827]">
                  {task.definition_of_done || '—'}
                </p>
              </div>
            </section>

            <section className="rounded-lg border border-[#E5E7EB] bg-white p-4">
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <div>
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
                    Allowed Write Paths
                  </h2>
                  <ul className="mt-2 space-y-1">
                    {task.allowed_write_paths.length === 0 ? (
                      <li className="text-xs text-[#6B7280]">None specified</li>
                    ) : (
                      task.allowed_write_paths.map((path) => (
                        <li
                          key={path}
                          className="rounded bg-[#F7F8FA] px-2 py-1 font-mono text-[11px] text-[#111827]"
                        >
                          {path}
                        </li>
                      ))
                    )}
                  </ul>
                </div>
                <div>
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
                    Context Paths
                  </h2>
                  <ul className="mt-2 space-y-1">
                    {task.context_paths.length === 0 ? (
                      <li className="text-xs text-[#6B7280]">None specified</li>
                    ) : (
                      task.context_paths.map((path) => (
                        <li
                          key={path}
                          className="rounded bg-[#F7F8FA] px-2 py-1 font-mono text-[11px] text-[#111827]"
                        >
                          {path}
                        </li>
                      ))
                    )}
                  </ul>
                </div>
              </div>
            </section>
          </div>

          {/* Right col: Contract & Gates */}
          <aside className="space-y-4">
            <section className="rounded-lg border border-[#E5E7EB] bg-white p-4">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
                Contract &amp; Gates
              </h2>

              <dl className="mt-3 space-y-2.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-[#6B7280]">Repository</dt>
                  <dd className="font-medium text-[#111827]">
                    {task.repository}
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-[#6B7280]">Branch</dt>
                  <dd className="font-mono text-[#111827]">
                    {task.branch || '—'}
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-[#6B7280]">Base SHA</dt>
                  <dd className="font-mono text-[#111827]">
                    {task.base_sha ? (
                      <span className="inline-flex items-center gap-1 rounded bg-amber-50 px-1.5 py-0.5 text-[11px] font-medium text-amber-800 border border-amber-200">
                        Pinned: {shortSha(task.base_sha)}
                      </span>
                    ) : task.status === 'DRAFT' || task.status === 'READY' ? (
                      <span className="inline-flex items-center gap-1 rounded bg-emerald-50 px-1.5 py-0.5 text-[11px] font-medium text-emerald-800 border border-emerald-200">
                        Auto (main @ dispatch)
                      </span>
                    ) : (
                      shortSha(task.base_sha)
                    )}
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-[#6B7280]">Head SHA</dt>
                  <dd className="font-mono text-[#111827]">
                    {shortSha(task.current_head_sha)}
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-[#6B7280]">Risk / Effort</dt>
                  <dd className="font-medium text-[#111827]">
                    {task.risk_level} / {task.requested_effort}
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-[#6B7280]">Review Rounds</dt>
                  <dd className="font-mono text-[#111827]">
                    {task.completed_review_rounds} / {task.max_review_rounds}
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-[#6B7280]">CI Gate</dt>
                  <dd>
                    <span
                      className={`inline-flex items-center rounded border px-2 py-0.5 font-mono text-[11px] font-medium ${
                        ciVerdict === 'PASS' || ciVerdict === 'GREEN'
                          ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                          : ciVerdict === 'FAIL' || ciVerdict === 'RED'
                            ? 'border-red-200 bg-red-50 text-red-700'
                            : 'border-amber-200 bg-amber-50 text-amber-700'
                      }`}
                    >
                      {task.ci_summary
                        ? `${ciVerdict} (PR #${task.ci_summary.pr_number})`
                        : '3/3 Pending'}
                    </span>
                  </dd>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-[#6B7280]">Updated</dt>
                  <dd className="text-[#111827]">
                    {formatTimestamp(task.updated_at)}
                  </dd>
                </div>
              </dl>

              <div className="mt-4 border-t border-[#E5E7EB] pt-3">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
                  Phase Agents
                </h3>
                {Object.keys(task.phase_assignments || {}).length === 0 ? (
                  <p className="mt-1.5 text-xs text-[#6B7280]">
                    Default role routing
                  </p>
                ) : (
                  <div className="mt-2 space-y-1.5">
                    {Object.entries(task.phase_assignments).map(
                      ([phase, assign]) => (
                        <div
                          key={phase}
                          className="flex items-center justify-between rounded border border-[#E5E7EB] bg-[#F7F8FA] px-2.5 py-1.5 text-[11px]"
                        >
                          <span className="font-mono font-medium text-[#111827]">
                            {phase}
                          </span>
                          <span className="text-[#6B7280]">
                            {assign.agent}
                            {assign.model ? ` · ${assign.model}` : ''}
                            {assign.effort ? ` (${assign.effort})` : ''}
                          </span>
                        </div>
                      ),
                    )}
                  </div>
                )}
              </div>
            </section>
          </aside>
        </div>

        {/* Live Task Logs Console (#181C25) */}
        <section className="overflow-hidden rounded-lg border border-[#E5E7EB] bg-[#181C25]">
          <div className="flex items-center justify-between border-b border-gray-800 px-4 py-2.5">
            <div className="flex items-center gap-2">
              <Terminal className="h-3.5 w-3.5 text-gray-400" />
              <span className="text-xs font-medium text-gray-200">
                Live Task Logs
              </span>
              <span
                className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] ${
                  logConnected
                    ? 'bg-emerald-950 text-emerald-300'
                    : 'bg-gray-800 text-gray-400'
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    logConnected ? 'bg-emerald-400' : 'bg-gray-500'
                  }`}
                />
                {logConnected ? 'SSE Connected' : 'Connecting'}
              </span>
            </div>

            <div className="flex items-center gap-3">
              <label className="flex items-center gap-1.5 text-[11px] text-gray-400">
                <input
                  type="checkbox"
                  checked={autoScroll}
                  onChange={(e) => setAutoScroll(e.target.checked)}
                  className="h-3 w-3 rounded border-gray-600 bg-gray-800"
                />
                Auto-scroll
              </label>
              <button
                type="button"
                onClick={() => setLogs([])}
                className="inline-flex items-center gap-1 text-[11px] text-gray-400 hover:text-gray-200"
              >
                <Trash2 className="h-3 w-3" />
                Clear
              </button>
            </div>
          </div>

          <div className="console-scroll h-64 overflow-y-auto p-3 font-mono text-[11px] leading-5 text-gray-200">
            {logs.length === 0 ? (
              <div className="text-gray-500">
                Waiting for task log events for {task.task_id}...
              </div>
            ) : (
              logs.map((line, index) => (
                <div
                  key={index}
                  className="whitespace-pre-wrap break-all border-b border-gray-800/40 py-0.5"
                >
                  {line}
                </div>
              ))
            )}
            <div ref={logEndRef} />
          </div>
        </section>
      </div>

      {showEditModal && (
        <EditTaskModal
          task={task}
          onClose={() => setShowEditModal(false)}
          onUpdated={() => {
            void loadDetail();
            onTaskMutated();
          }}
        />
      )}
    </div>
  );
}
