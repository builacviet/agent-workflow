import { FormEvent, useState } from 'react';
import { X } from 'lucide-react';
import { createTask } from '../api/client';
import type { TaskSummary } from '../types/api';

interface NewTaskModalProps {
  isOpen: boolean;
  defaultRepository: string;
  onClose: () => void;
  onCreated: (task: TaskSummary) => void;
}

function splitLines(raw: string): string[] {
  return raw
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
}

export function NewTaskModal({
  isOpen,
  defaultRepository,
  onClose,
  onCreated,
}: NewTaskModalProps) {
  const [taskId, setTaskId] = useState('');
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [repository, setRepository] = useState(
    defaultRepository || 'builacviet/agent-workflow',
  );
  const [acceptanceCriteria, setAcceptanceCriteria] = useState('');
  const [definitionOfDone, setDefinitionOfDone] = useState(
    'All acceptance criteria verified; scoped tests and lint pass.',
  );
  const [effort, setEffort] = useState('medium');
  const [riskLevel, setRiskLevel] = useState('low');
  const [priority, setPriority] = useState('100');
  const [contextPaths, setContextPaths] = useState('');
  const [allowedWritePaths, setAllowedWritePaths] = useState('');
  const [authorize, setAuthorize] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  if (!isOpen) return null;

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError('');
    if (!taskId.trim() || !title.trim() || !description.trim() || !repository.trim()) {
      setError('Task ID, title, description, and repository are required.');
      return;
    }

    setSubmitting(true);
    try {
      const writePaths = splitLines(allowedWritePaths);
      const created = await createTask({
        task_id: taskId.trim(),
        title: title.trim(),
        description: description.trim(),
        acceptance_criteria: splitLines(acceptanceCriteria),
        definition_of_done: definitionOfDone.trim(),
        repository: repository.trim(),
        requested_effort: effort,
        risk_level: riskLevel,
        require_verified_effort: false,
        context_paths: splitLines(contextPaths),
        allowed_write_paths: writePaths.length > 0 ? writePaths : null,
        priority: Number.parseInt(priority, 10) || 100,
        authorize,
      });
      onCreated(created);
      onClose();
    } catch (err) {
      setError((err as Error).message || 'Failed to create task.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4">
      <div className="flex max-h-[90vh] w-full max-w-xl flex-col rounded-lg border border-[#E5E7EB] bg-white shadow-lg">
        <div className="flex items-center justify-between border-b border-[#E5E7EB] px-5 py-3.5">
          <h2 className="text-sm font-semibold text-[#111827]">Create New Task</h2>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-[#6B7280] hover:bg-[#F7F8FA] hover:text-[#111827]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="flex-1 space-y-3.5 overflow-y-auto p-5">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-medium text-[#111827]">
                Task ID *
              </label>
              <input
                type="text"
                value={taskId}
                onChange={(e) => setTaskId(e.target.value)}
                placeholder="SH-05-3A"
                className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-[#111827]">
                Repository *
              </label>
              <input
                type="text"
                value={repository}
                onChange={(e) => setRepository(e.target.value)}
                placeholder="owner/repo"
                className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
              />
            </div>
          </div>

          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Title *
            </label>
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Short imperative task title"
              className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Description *
            </label>
            <textarea
              rows={3}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Detailed task objective and technical context"
              className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Acceptance Criteria (one per line)
            </label>
            <textarea
              rows={3}
              value={acceptanceCriteria}
              onChange={(e) => setAcceptanceCriteria(e.target.value)}
              placeholder="AC-01: ..."
              className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-[#111827]">
              Definition of Done
            </label>
            <input
              type="text"
              value={definitionOfDone}
              onChange={(e) => setDefinitionOfDone(e.target.value)}
              className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
            />
          </div>

          <div className="grid grid-cols-3 gap-3">
            <div>
              <label className="block text-xs font-medium text-[#111827]">
                Effort
              </label>
              <select
                value={effort}
                onChange={(e) => setEffort(e.target.value)}
                className="mt-1 w-full rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
              >
                <option value="low">low</option>
                <option value="medium">medium</option>
                <option value="high">high</option>
                <option value="xhigh">xhigh</option>
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-[#111827]">
                Risk Level
              </label>
              <select
                value={riskLevel}
                onChange={(e) => setRiskLevel(e.target.value)}
                className="mt-1 w-full rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1.5 text-sm text-[#111827] focus:border-[#111827] focus:outline-none"
              >
                <option value="low">low</option>
                <option value="medium">medium</option>
                <option value="high">high</option>
              </select>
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

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-medium text-[#111827]">
                Context Paths (one per line)
              </label>
              <textarea
                rows={2}
                value={contextPaths}
                onChange={(e) => setContextPaths(e.target.value)}
                placeholder="src/agent_workflow/..."
                className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-[#111827]">
                Allowed Write Paths (one per line)
              </label>
              <textarea
                rows={2}
                value={allowedWritePaths}
                onChange={(e) => setAllowedWritePaths(e.target.value)}
                placeholder="frontend&#10;tests/..."
                className="mt-1 w-full rounded-md border border-[#E5E7EB] px-3 py-1.5 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
              />
            </div>
          </div>

          <label className="flex items-center gap-2 text-xs text-[#111827]">
            <input
              type="checkbox"
              checked={authorize}
              onChange={(e) => setAuthorize(e.target.checked)}
              className="h-3.5 w-3.5 rounded border-[#E5E7EB]"
            />
            <span>Authorize immediately (enqueue as QUEUED instead of DRAFT)</span>
          </label>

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
              {submitting ? 'Creating...' : 'Create Task'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
