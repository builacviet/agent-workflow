import { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  GitBranch,
  Plus,
  RefreshCw,
  Search,
} from 'lucide-react';
import { getTaskDetail } from '../api/client';
import type { TaskSummary } from '../types/api';
import {
  KANBAN_COLUMNS,
  isBlockedStatus,
  mapStatusToColumn,
  shortSha,
} from '../utils/status';
import { StatusBadge } from './StatusBadge';

interface KanbanBoardProps {
  tasks: TaskSummary[];
  loading: boolean;
  error: string;
  onRefresh: () => void;
  onSelectTask: (taskId: string) => void;
  onOpenNewTask: () => void;
}

export function KanbanBoard({
  tasks,
  loading,
  error,
  onRefresh,
  onSelectTask,
  onOpenNewTask,
}: KanbanBoardProps) {
  const [selectedRepo, setSelectedRepo] = useState<string>('ALL');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [blockedSnippets, setBlockedSnippets] = useState<Record<string, string>>(
    {},
  );

  const repositories = useMemo(() => {
    const set = new Set<string>();
    for (const task of tasks) {
      if (task.repository) set.add(task.repository);
    }
    return Array.from(set).sort();
  }, [tasks]);

  const filteredTasks = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return tasks.filter((task) => {
      if (selectedRepo !== 'ALL' && task.repository !== selectedRepo) {
        return false;
      }
      if (!q) return true;
      return (
        task.task_id.toLowerCase().includes(q) ||
        task.title.toLowerCase().includes(q)
      );
    });
  }, [tasks, selectedRepo, searchQuery]);

  // Lazily fetch sanitized dispatch error detail for visible BLOCKED cards
  useEffect(() => {
    const blockedIds = filteredTasks
      .filter((t) => isBlockedStatus(t.status))
      .map((t) => t.task_id)
      .filter((id) => blockedSnippets[id] === undefined);

    if (blockedIds.length === 0) return;

    let cancelled = false;
    const loadSnippets = async () => {
      const updates: Record<string, string> = {};
      await Promise.all(
        blockedIds.slice(0, 10).map(async (id) => {
          try {
            const detail = await getTaskDetail(id);
            const msg = detail.latest_dispatch?.detail?.trim();
            updates[id] = msg || `Task is ${detail.status}`;
          } catch {
            updates[id] = 'Blocked — open task for dispatch details';
          }
        }),
      );
      if (!cancelled && Object.keys(updates).length > 0) {
        setBlockedSnippets((prev) => ({ ...prev, ...updates }));
      }
    };

    void loadSnippets();
    return () => {
      cancelled = true;
    };
  }, [filteredTasks, blockedSnippets]);

  const tasksByColumn = useMemo(() => {
    const grouped: Record<string, TaskSummary[]> = {};
    for (const col of KANBAN_COLUMNS) {
      grouped[col.id] = [];
    }
    for (const task of filteredTasks) {
      const colId = mapStatusToColumn(task.status);
      if (colId && grouped[colId]) {
        grouped[colId].push(task);
      }
    }
    return grouped;
  }, [filteredTasks]);

  return (
    <div className="flex h-full flex-col">
      {/* Header Toolbar */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E5E7EB] bg-white px-6 py-3.5">
        <div>
          <h1 className="text-base font-semibold text-[#111827]">
            Kanban Board
          </h1>
          <p className="text-xs text-[#6B7280]">
            {filteredTasks.length} of {tasks.length} tasks
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#6B7280]" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search task_id or title..."
              className="w-56 rounded-md border border-[#E5E7EB] bg-[#F7F8FA] py-1.5 pl-8 pr-3 text-xs text-[#111827] placeholder-[#6B7280] focus:border-[#111827] focus:bg-white focus:outline-none"
            />
          </div>

          <select
            aria-label="Filter by repository"
            value={selectedRepo}
            onChange={(e) => setSelectedRepo(e.target.value)}
            className="rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1.5 text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
          >
            <option value="ALL">All repositories</option>
            {repositories.map((repo) => (
              <option key={repo} value={repo}>
                {repo}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={onRefresh}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1.5 text-xs font-medium text-[#111827] hover:bg-[#F7F8FA] disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Refresh</span>
          </button>

          <button
            type="button"
            onClick={onOpenNewTask}
            className="inline-flex items-center gap-1.5 rounded-md bg-[#111827] px-3 py-1.5 text-xs font-medium text-white hover:bg-black"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>New Task</span>
          </button>
        </div>
      </header>

      {error && (
        <div className="mx-6 mt-4 rounded-md border border-red-200 bg-red-50 px-3.5 py-2 text-xs text-red-700">
          {error}
        </div>
      )}

      {/* Columns */}
      <div className="flex-1 overflow-x-auto p-6">
        <div className="grid min-w-[1520px] grid-cols-8 gap-4">
          {KANBAN_COLUMNS.map((column) => {
            const colTasks = tasksByColumn[column.id] || [];
            return (
              <section
                key={column.id}
                className="flex min-h-[540px] flex-col rounded-lg border border-[#E5E7EB] bg-[#F7F8FA]"
              >
                <div className="flex items-center justify-between border-b border-[#E5E7EB] bg-white/70 px-3 py-2.5 rounded-t-lg">
                  <div className="flex items-center gap-2">
                    <span className={`h-2 w-2 rounded-full ${column.dotColor}`} />
                    <span className="text-xs font-semibold tracking-tight text-[#111827]">
                      {column.label}
                    </span>
                  </div>
                  <span className="rounded bg-gray-100 px-1.5 py-0.5 text-[11px] font-medium text-[#6B7280]">
                    {colTasks.length}
                  </span>
                </div>

                <div className="flex-1 space-y-2.5 p-2.5">
                  {colTasks.length === 0 ? (
                    <div className="rounded-md border border-dashed border-[#E5E7EB] py-8 text-center text-[11px] text-[#6B7280]">
                      No tasks
                    </div>
                  ) : (
                    colTasks.map((task) => {
                      const blocked = isBlockedStatus(task.status);
                      const errorLine = blocked
                        ? blockedSnippets[task.task_id] ||
                          `${task.status} — inspect dispatch detail`
                        : null;

                      return (
                        <button
                          key={task.task_id}
                          type="button"
                          onClick={() => onSelectTask(task.task_id)}
                          className="w-full rounded-md border border-[#E5E7EB] bg-white p-3 text-left transition-colors hover:border-gray-300"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="shrink-0 whitespace-nowrap font-mono text-[11px] font-semibold text-[#111827]">
                              {task.task_id}
                            </span>
                            <StatusBadge status={task.status} compact />
                          </div>

                          <div className="mt-1.5 line-clamp-2 text-xs font-medium leading-snug text-[#111827]">
                            {task.title}
                          </div>

                          {errorLine && (
                            <div className="mt-2 flex items-start gap-1.5 rounded border border-red-200 bg-red-50 px-2 py-1 text-[11px] text-red-700">
                              <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                              <span className="line-clamp-1">{errorLine}</span>
                            </div>
                          )}

                          <div className="mt-2.5 flex items-center justify-between gap-2 text-[11px] text-[#6B7280]">
                            <span className="truncate">{task.repository}</span>
                            <span className="inline-flex shrink-0 items-center gap-1 font-mono">
                              <GitBranch className="h-3 w-3" />
                              {task.branch ? task.branch : shortSha(task.base_sha)}
                            </span>
                          </div>

                          <div className="mt-1.5 flex items-center gap-2 text-[10px] text-[#6B7280]">
                            <span className="rounded bg-[#F7F8FA] px-1.5 py-0.5 border border-[#E5E7EB]">
                              risk:{task.risk_level}
                            </span>
                            <span className="rounded bg-[#F7F8FA] px-1.5 py-0.5 border border-[#E5E7EB]">
                              {task.requested_effort}
                            </span>
                            <span className="ml-auto">p{task.priority}</span>
                          </div>
                        </button>
                      );
                    })
                  )}
                </div>
              </section>
            );
          })}
        </div>
      </div>
    </div>
  );
}
