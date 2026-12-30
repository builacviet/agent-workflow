import { FormEvent, useState } from 'react';
import { Plus, Trash2, X } from 'lucide-react';
import { updateTask } from '../api/client';
import type { PhaseAssignment, TaskDetail, TaskSummary } from '../types/api';

interface EditTaskModalProps {
  task: TaskDetail;
  onClose: () => void;
  onUpdated: (summary: TaskSummary) => void;
}

interface PhaseRow {
  phase: string;
  agent: string;
  model: string;
  effort: string;
}

function splitLines(raw: string): string[] {
  return raw
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
}

export function EditTaskModal({ task, onClose, onUpdated }: EditTaskModalProps) {
  const [title, setTitle] = useState(task.title);
  const [description, setDescription] = useState(task.description);
  const [acceptanceCriteria, setAcceptanceCriteria] = useState(
    task.acceptance_criteria.join('\n'),
  );
  const [priority, setPriority] = useState(String(task.priority));
  const [allowedWritePaths, setAllowedWritePaths] = useState(
    task.allowed_write_paths.join('\n'),
  );
  const [phaseRows, setPhaseRows] = useState<PhaseRow[]>(() =>
    Object.entries(task.phase_assignments || {}).map(([phase, val]) => ({
      phase,
      agent: val.agent || '',
      model: val.model || '',
      effort: val.effort || '',
    })),
  );
  const [submitting, setSubmitting] = useState(false);
  const [allowProtectedPaths, setAllowProtectedPaths] = useState(false);
  const [error, setError] = useState('');

  const handleAddPhaseRow = () => {
    setPhaseRows((prev) => [
      ...prev,
      { phase: 'dev.code', agent: '', model: '', effort: '' },
    ]);
  };

  const handleRemovePhaseRow = (index: number) => {
    setPhaseRows((prev) => prev.filter((_, idx) => idx !== index));
  };

  const handlePhaseChange = (
    index: number,
    field: keyof PhaseRow,
    value: string,
  ) => {
    setPhaseRows((prev) =>
      prev.map((row, idx) => (idx === index ? { ...row, [field]: value } : row)),
    );
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError('');

    if (!title.trim()) {
      setError('Title is required.');
      return;
    }

    const phaseAssignments: Record<string, PhaseAssignment> = {};
    for (const row of phaseRows) {
      const phaseKey = row.phase.trim();
      const agentVal = row.agent.trim();
      if (!phaseKey && !agentVal) continue;
      if (!phaseKey || !agentVal) {
        setError('Each phase assignment row requires both phase and agent.');
        return;
      }
      phaseAssignments[phaseKey] = {
        agent: agentVal,
        ...(row.model.trim() ? { model: row.model.trim() } : {}),
        ...(row.effort.trim() ? { effort: row.effort.trim() } : {}),
      };
    }

    setSubmitting(true);
    try {
      const updated = await updateTask(task.task_id, {
        title: title.trim(),
        description: description.trim(),
        acceptance_criteria: splitLines(acceptanceCriteria),
        priority: Number.parseInt(priority, 10) || 100,
        allowed_write_paths: splitLines(allowedWritePaths),
        ...(allowProtectedPaths ? { allow_protected_paths: true } : {}),
        phase_assignments: phaseAssignments,
      });
      onUpdated(updated);
      onClose();
    } catch (err) {
      setError((err as Error).message || 'Failed to update task.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4">
      <div className="flex max-h-[90vh] w-full max-w-2xl flex-col rounded-lg border border-[#E5E7EB] bg-white shadow-lg">
        <div className="flex items-center justify-between border-b border-[#E5E7EB] px-5 py-3.5">
          <div>
            <h2 className="text-sm font-semibold text-[#111827]">
              Edit DRAFT Task — {task.task_id}
            </h2>
            <p className="text-xs text-[#6B7280]">
              Modify contract fields before authorizing
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-[#6B7280] hover:bg-[#F7F8FA] hover:text-[#111827]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="flex-1 space-y-4 overflow-y-auto p-5">
          <div className="grid grid-cols-4 gap-3">
            <div className="col-span-3">
              <label className="block text-xs font-medium text-[#111827]">
                Title *
              </label>
              <input
                type="text"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-[#111827]">
                Priority
              </label>
              <input
                type="number"
                value={priority}
                onChange={(e) => setPriority(e.target.value)}
                className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
              />
            </div>
          </div>

          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Description
            </label>
            <textarea
              rows={2}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Acceptance Criteria (one per line)
            </label>
            <textarea
              rows={4}
              value={acceptanceCriteria}
              onChange={(e) => setAcceptanceCriteria(e.target.value)}
              className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Allowed Write Paths (one per line)
            </label>
            <textarea
              rows={3}
              value={allowedWritePaths}
              onChange={(e) => setAllowedWritePaths(e.target.value)}
              className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
            />
            <label className="mt-2 flex items-center gap-2 text-xs text-amber-800">
              <input
                type="checkbox"
                checked={allowProtectedPaths}
                onChange={(e) => setAllowProtectedPaths(e.target.checked)}
              />
              Allow protected paths (Owner HIGH approval)
            </label>
          </div>

          <div>
            <div className="flex items-center justify-between">
              <label className="block text-xs font-medium text-[#111827]">
                Phase Assignments
              </label>
              <button
                type="button"
                onClick={handleAddPhaseRow}
                className="inline-flex items-center gap-1 rounded border border-[#E5E7EB] bg-white px-2 py-1 text-[11px] font-medium text-[#111827] hover:bg-[#F7F8FA]"
              >
                <Plus className="h-3 w-3" />
                Add Phase
              </button>
            </div>
            {phaseRows.length === 0 ? (
              <p className="mt-1.5 text-xs text-[#6B7280]">
                No phase overrides configured (using default role routing).
              </p>
            ) : (
              <div className="mt-2 space-y-2">
                {phaseRows.map((row, idx) => (
                  <div key={idx} className="grid grid-cols-12 items-center gap-2">
                    <input
                      type="text"
                      value={row.phase}
                      onChange={(e) =>
                        handlePhaseChange(idx, 'phase', e.target.value)
                      }
                      placeholder="phase (e.g. dev.code)"
                      className="col-span-3 rounded-md border border-[#E5E7EB] px-2.5 py-1 text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                    />
                    <input
                      type="text"
                      value={row.agent}
                      onChange={(e) =>
                        handlePhaseChange(idx, 'agent', e.target.value)
                      }
                      placeholder="agent_id"
                      className="col-span-4 rounded-md border border-[#E5E7EB] px-2.5 py-1 text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                    />
                    <input
                      type="text"
                      value={row.model}
                      onChange={(e) =>
                        handlePhaseChange(idx, 'model', e.target.value)
                      }
                      placeholder="model (optional)"
                      className="col-span-3 rounded-md border border-[#E5E7EB] px-2.5 py-1 text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                    />
                    <input
                      type="text"
                      value={row.effort}
                      onChange={(e) =>
                        handlePhaseChange(idx, 'effort', e.target.value)
                      }
                      placeholder="effort"
                      className="col-span-1 rounded-md border border-[#E5E7EB] px-2 py-1 text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => handleRemovePhaseRow(idx)}
                      className="col-span-1 flex justify-center rounded p-1 text-[#6B7280] hover:bg-red-50 hover:text-red-600"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          {error && (
            <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
              {error}
            </div>
          )}

          <div className="flex justify-end gap-2 border-t border-[#E5E7EB] pt-3">
            <button
              type="button"
              onClick={onClose}
              className="rounded-md border border-[#E5E7EB] bg-white px-3 py-1.5 text-xs font-medium text-[#6B7280] hover:bg-[#F7F8FA]"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="rounded-md bg-[#111827] px-3.5 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50"
            >
              {submitting ? 'Saving...' : 'Save Changes'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
