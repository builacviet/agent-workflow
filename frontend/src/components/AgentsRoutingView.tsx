import { FormEvent, useCallback, useEffect, useMemo, useState } from 'react';
import { Plus, RefreshCw, Save, Trash2 } from 'lucide-react';
import {
  deleteAgent,
  deleteRuntimeModel,
  listRuntimeModels,
  upsertRuntimeModel,
  getStoredAuthToken,
  listAgentCatalog,
  listAgents,
  listRoleRouting,
  upsertAgent,
  upsertRoleRouting,
} from '../api/client';
import type {
  AgentCatalogEntry,
  AgentConfig,
  RuntimeModelConfig,
  UpsertRuntimeModelPayload,
  DeleteRoutingMatrixPayload,
  EffortLevel,
  RoleRoutingConfig,
  RoutingMatrixEntry,
  TaskTier,
  UpsertRoutingMatrixPayload,
} from '../types/api';

interface AgentDraft {
  agent_id: string;
  runtime: string;
  provider: string;
  default_model: string;
  default_effort: string;
  allowed_models_text: string;
  enabled: boolean;
}

function toDraft(agent: AgentConfig): AgentDraft {
  return {
    agent_id: agent.agent_id,
    runtime: agent.runtime,
    provider: agent.provider,
    default_model: agent.default_model,
    default_effort: agent.default_effort ?? '',
    allowed_models_text: agent.allowed_models.join(', '),
    enabled: agent.enabled,
  };
}

interface RoutingMatrixDraft {
  key: string;
  original_preferred_model: string;
  role: string;
  phase: string;
  worker_profile: string;
  task_tier: TaskTier;
  preferred_model: string;
  preferred_effort: EffortLevel | '';
  priority: string;
  quota_bucket: string;
}

function matrixKey(entry: {
  role: string;
  phase: string;
  worker_profile: string;
  task_tier: string;
  preferred_model: string;
}): string {
  return `${entry.role}:${entry.phase}:${entry.worker_profile}:${entry.task_tier}:${entry.preferred_model}`;
}

function toMatrixDraft(entry: RoutingMatrixEntry): RoutingMatrixDraft {
  return {
    key: matrixKey(entry),
    original_preferred_model: entry.preferred_model,
    role: entry.role,
    phase: entry.phase,
    worker_profile: entry.worker_profile,
    task_tier: entry.task_tier,
    preferred_model: entry.preferred_model,
    preferred_effort: entry.preferred_effort ?? '',
    priority: String(entry.priority),
    quota_bucket: entry.quota_bucket,
  };
}

async function requestRoutingMatrix<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...(init.body ? { 'Content-Type': 'application/json' } : {}),
  };
  const token = getStoredAuthToken();
  if (token) {
    headers.Authorization = `Basic ${token}`;
  }
  const response = await fetch(path, {
    ...init,
    headers,
    credentials: 'same-origin',
  });
  const text = await response.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }
  if (!response.ok) {
    const detail =
      parsed && typeof parsed === 'object' && 'detail' in parsed
        ? String((parsed as { detail: unknown }).detail)
        : response.statusText || `HTTP ${response.status}`;
    throw new Error(detail);
  }
  return parsed as T;
}

export function AgentsRoutingView() {
  const [runtimeModels, setRuntimeModels] = useState<RuntimeModelConfig[]>([]);
  const [catalog, setCatalog] = useState<AgentCatalogEntry[]>([]);
  const [agents, setAgents] = useState<AgentDraft[]>([]);
  const [routings, setRoutings] = useState<RoleRoutingConfig[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [savingAgentId, setSavingAgentId] = useState<string | null>(null);
  const [savingRoutingKey, setSavingRoutingKey] = useState<string | null>(null);
  const [matrixEntries, setMatrixEntries] = useState<RoutingMatrixDraft[]>([]);
  const [savingMatrixKey, setSavingMatrixKey] = useState<string | null>(null);
  const [filterRolePhase, setFilterRolePhase] = useState('all');
  const [filterProfile, setFilterProfile] = useState('all');
  const [filterTier, setFilterTier] = useState<'all' | TaskTier>('all');
  const [newMatrixEntry, setNewMatrixEntry] = useState<{
    role: string;
    phase: string;
    worker_profile: string;
    task_tier: TaskTier;
    preferred_model: string;
    preferred_effort: EffortLevel | '';
    priority: string;
    quota_bucket: string;
  }>({
    role: 'dev',
    phase: 'code',
    worker_profile: 'backend-py',
    task_tier: 'standard',
    preferred_model: '',
    preferred_effort: 'medium',
    priority: '10',
    quota_bucket: 'gemini',
  });

  // Add Agent form state
  const [showAddAgent, setShowAddAgent] = useState(false);
  const [newAgent, setNewAgent] = useState<AgentDraft>({
    agent_id: '',
    runtime: 'codex',
    provider: 'openai',
    default_model: '',
    default_effort: 'medium',
    allowed_models_text: '',
    enabled: true,
  });

  // Add Routing form state
  const [newRouting, setNewRouting] = useState({
    role: 'dev',
    phase: 'dev.code',
    default_agent: '',
  });

  const loadData = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [agentList, routingList, catalogList, matrixData, modelList] = await Promise.all([
        listAgents(),
        listRoleRouting(),
        listAgentCatalog(),
        requestRoutingMatrix<{ routing_matrix: RoutingMatrixEntry[] }>(
          '/api/routing-matrix',
        ),
        listRuntimeModels(),
      ]);
      setRuntimeModels(modelList);
      setAgents(agentList.map(toDraft));
      setRoutings(routingList);
      setCatalog(catalogList);
      setMatrixEntries(matrixData.routing_matrix.map(toMatrixDraft));
    } catch (err) {
      setError((err as Error).message || 'Failed to load agents & routing.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleAgentField = <K extends keyof AgentDraft>(
    agentId: string,
    field: K,
    value: AgentDraft[K],
  ) => {
    setAgents((prev) =>
      prev.map((a) => (a.agent_id === agentId ? { ...a, [field]: value } : a)),
    );
  };

  const handleDeleteAgent = async (agentId: string) => {
    setError('');
    setNotice('');
    setSavingAgentId(agentId);
    try {
      await deleteAgent(agentId);
      setNotice(`Removed orphaned agent "${agentId}".`);
      await loadData();
    } catch (err) {
      setError((err as Error).message || `Failed to remove agent ${agentId}.`);
    } finally {
      setSavingAgentId(null);
    }
  };

  const handleSaveAgent = async (draft: AgentDraft) => {
    setError('');
    setNotice('');
    setSavingAgentId(draft.agent_id);
    try {
      const allowedModels = draft.allowed_models_text
        .split(',')
        .map((m) => m.trim())
        .filter(Boolean);
      await upsertAgent({
        agent_id: draft.agent_id,
        runtime: draft.runtime.trim(),
        provider: draft.provider.trim(),
        default_model: draft.default_model.trim(),
        default_effort: draft.default_effort.trim() || null,
        allowed_models: allowedModels,
        enabled: draft.enabled,
      });
      setNotice(`Saved agent "${draft.agent_id}".`);
      await loadData();
    } catch (err) {
      setError((err as Error).message || `Failed to save agent ${draft.agent_id}.`);
    } finally {
      setSavingAgentId(null);
    }
  };

  const handleCreateAgent = async (e: FormEvent) => {
    e.preventDefault();
    if (!newAgent.agent_id.trim() || !newAgent.default_model.trim()) {
      setError('Agent ID and default model are required.');
      return;
    }
    await handleSaveAgent({
      ...newAgent,
      agent_id: newAgent.agent_id.trim(),
    });
    setShowAddAgent(false);
    setNewAgent({
      agent_id: '',
      runtime: 'codex',
      provider: 'openai',
      default_model: '',
      default_effort: 'medium',
      allowed_models_text: '',
      enabled: true,
    });
  };

  const handleRoutingChange = (
    role: string,
    phase: string,
    defaultAgent: string,
  ) => {
    setRoutings((prev) =>
      prev.map((r) =>
        r.role === role && r.phase === phase
          ? { ...r, default_agent: defaultAgent }
          : r,
      ),
    );
  };

  const handleSaveRouting = async (routing: {
    role: string;
    phase: string;
    default_agent: string;
  }) => {
    const key = `${routing.role}:${routing.phase}`;
    setError('');
    setNotice('');
    setSavingRoutingKey(key);
    try {
      await upsertRoleRouting({
        role: routing.role.trim(),
        phase: routing.phase.trim(),
        default_agent: routing.default_agent.trim(),
      });
      setNotice(`Saved routing ${routing.role} / ${routing.phase}.`);
      await loadData();
    } catch (err) {
      setError((err as Error).message || 'Failed to save role routing.');
    } finally {
      setSavingRoutingKey(null);
    }
  };

  const handleCreateRouting = async (e: FormEvent) => {
    e.preventDefault();
    if (
      !newRouting.role.trim() ||
      !newRouting.phase.trim() ||
      !newRouting.default_agent.trim()
    ) {
      setError('Role, phase, and default agent are required.');
      return;
    }
    await handleSaveRouting(newRouting);
    setNewRouting({ role: 'dev', phase: 'dev.code', default_agent: '' });
  };

  const rolePhaseOptions = useMemo(
    () =>
      Array.from(new Set(matrixEntries.map((e) => `${e.role}/${e.phase}`))).sort(),
    [matrixEntries],
  );

  const profileOptions = useMemo(
    () => Array.from(new Set(matrixEntries.map((e) => e.worker_profile))).sort(),
    [matrixEntries],
  );

  const filteredMatrixEntries = useMemo(
    () =>
      matrixEntries.filter((entry) => {
        if (
          filterRolePhase !== 'all' &&
          `${entry.role}/${entry.phase}` !== filterRolePhase
        ) {
          return false;
        }
        if (
          filterProfile !== 'all' &&
          entry.worker_profile !== filterProfile
        ) {
          return false;
        }
        if (filterTier !== 'all' && entry.task_tier !== filterTier) {
          return false;
        }
        return true;
      }),
    [matrixEntries, filterRolePhase, filterProfile, filterTier],
  );

  const handleMatrixField = <K extends keyof RoutingMatrixDraft>(
    key: string,
    field: K,
    value: RoutingMatrixDraft[K],
  ) => {
    setMatrixEntries((prev) =>
      prev.map((item) => (item.key === key ? { ...item, [field]: value } : item)),
    );
  };

  const handleSaveMatrixEntry = async (draft: RoutingMatrixDraft) => {
    const priorityNum = Number.parseInt(draft.priority, 10);
    if (!Number.isInteger(priorityNum) || priorityNum < 0) {
      setError('Priority must be a non-negative integer.');
      return;
    }
    if (!draft.preferred_model.trim() || !draft.quota_bucket.trim()) {
      setError('Preferred model and quota bucket are required.');
      return;
    }
    setError('');
    setNotice('');
    setSavingMatrixKey(draft.key);
    try {
      const payload: UpsertRoutingMatrixPayload = {
        role: draft.role.trim(),
        phase: draft.phase.trim(),
        worker_profile: draft.worker_profile.trim(),
        task_tier: draft.task_tier,
        preferred_model: draft.preferred_model.trim(),
        preferred_effort: draft.preferred_effort || null,
        priority: priorityNum,
        quota_bucket: draft.quota_bucket.trim(),
      };
      await requestRoutingMatrix<{ routing_matrix: RoutingMatrixEntry }>(
        '/api/routing-matrix',
        {
          method: 'PUT',
          body: JSON.stringify(payload),
        },
      );
      if (
        draft.original_preferred_model &&
        draft.original_preferred_model !== payload.preferred_model
      ) {
        const delPayload: DeleteRoutingMatrixPayload = {
          role: payload.role,
          phase: payload.phase,
          worker_profile: payload.worker_profile,
          task_tier: payload.task_tier,
          preferred_model: draft.original_preferred_model,
        };
        await requestRoutingMatrix('/api/routing-matrix', {
          method: 'DELETE',
          body: JSON.stringify(delPayload),
        });
      }
      setNotice(
        `Saved routing matrix entry ${payload.role}/${payload.phase} (${payload.worker_profile}, ${payload.task_tier}, ${payload.preferred_model}).`,
      );
      await loadData();
    } catch (err) {
      setError((err as Error).message || 'Failed to save routing matrix entry.');
    } finally {
      setSavingMatrixKey(null);
    }
  };

  const handleDeleteMatrixEntry = async (draft: RoutingMatrixDraft) => {
    setError('');
    setNotice('');
    setSavingMatrixKey(draft.key);
    try {
      const payload: DeleteRoutingMatrixPayload = {
        role: draft.role,
        phase: draft.phase,
        worker_profile: draft.worker_profile,
        task_tier: draft.task_tier,
        preferred_model: draft.original_preferred_model,
      };
      await requestRoutingMatrix('/api/routing-matrix', {
        method: 'DELETE',
        body: JSON.stringify(payload),
      });
      setNotice(
        `Deleted routing matrix entry ${draft.role}/${draft.phase} (${draft.original_preferred_model}).`,
      );
      await loadData();
    } catch (err) {
      setError(
        (err as Error).message || 'Failed to delete routing matrix entry.',
      );
    } finally {
      setSavingMatrixKey(null);
    }
  };

  const handleCreateMatrixEntry = async (e: FormEvent) => {
    e.preventDefault();
    const priorityNum = Number.parseInt(newMatrixEntry.priority, 10);
    if (
      !newMatrixEntry.role.trim() ||
      !newMatrixEntry.phase.trim() ||
      !newMatrixEntry.worker_profile.trim() ||
      !newMatrixEntry.preferred_model.trim() ||
      !newMatrixEntry.quota_bucket.trim()
    ) {
      setError(
        'Role, phase, worker profile, preferred model, and quota bucket are required.',
      );
      return;
    }
    if (!Number.isInteger(priorityNum) || priorityNum < 0) {
      setError('Priority must be a non-negative integer.');
      return;
    }
    setError('');
    setNotice('');
    setSavingMatrixKey('new');
    try {
      const payload: UpsertRoutingMatrixPayload = {
        role: newMatrixEntry.role.trim(),
        phase: newMatrixEntry.phase.trim(),
        worker_profile: newMatrixEntry.worker_profile.trim(),
        task_tier: newMatrixEntry.task_tier,
        preferred_model: newMatrixEntry.preferred_model.trim(),
        preferred_effort: newMatrixEntry.preferred_effort || null,
        priority: priorityNum,
        quota_bucket: newMatrixEntry.quota_bucket.trim(),
      };
      await requestRoutingMatrix('/api/routing-matrix', {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      setNotice(
        `Added routing matrix entry ${payload.role}/${payload.phase} (${payload.preferred_model}).`,
      );
      setNewMatrixEntry((prev) => ({ ...prev, preferred_model: '' }));
      await loadData();
    } catch (err) {
      setError((err as Error).message || 'Failed to add routing matrix entry.');
    } finally {
      setSavingMatrixKey(null);
    }
  };

  return (
    <div className="flex h-full flex-col overflow-y-auto">
      <header className="flex items-center justify-between border-b border-[#E5E7EB] bg-white px-6 py-3.5">
        <div>
          <h1 className="text-base font-semibold text-[#111827]">
            Agents &amp; Role Routing
          </h1>
          <p className="text-xs text-[#6B7280]">
            Manage dynamic agent registry and per-phase routing defaults
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void loadData()}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1.5 text-xs font-medium text-[#111827] hover:bg-[#F7F8FA]"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Refresh</span>
          </button>
          <button
            type="button"
            onClick={() => setShowAddAgent((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-md bg-[#111827] px-3 py-1.5 text-xs font-medium text-white hover:bg-black"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>Add Agent</span>
          </button>
        </div>
      </header>

      <div className="space-y-6 p-6">
        {error && (
          <div className="rounded-md border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700">
            {error}
          </div>
        )}
        {notice && (
          <div className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-700">
            {notice}
          </div>
        )}

        {showAddAgent && (
          <form
            onSubmit={handleCreateAgent}
            className="rounded-lg border border-[#E5E7EB] bg-white p-4"
          >
            <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
              New Agent Configuration
            </h2>
            <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
              <select
                value={newAgent.agent_id}
                onChange={(e) =>
                  setNewAgent((p) => {
                    const selected = catalog.find((item) => item.id === e.target.value);
                    return selected
                      ? {
                          ...p,
                          agent_id: selected.id,
                          runtime: selected.runtime,
                          allowed_models_text: (selected.allowed_models ?? []).join(', '),
                          provider: selected.allowed_providers?.[0] ?? p.provider,
                        }
                      : { ...p, agent_id: '' };
                  })
                }
                className="rounded-md border border-[#E5E7EB] px-2.5 py-1.5 text-xs"
              >
                <option value="">Select YAML catalog agent</option>
                {catalog.map((item) => <option key={item.id} value={item.id}>{item.id}</option>)}
              </select>
              <input
                type="text"
                placeholder="runtime (e.g. codex)"
                value={newAgent.runtime}
                onChange={(e) =>
                  setNewAgent((p) => ({ ...p, runtime: e.target.value }))
                }
                className="rounded-md border border-[#E5E7EB] px-2.5 py-1.5 text-xs"
              />
              <input
                type="text"
                placeholder="provider (e.g. openai)"
                value={newAgent.provider}
                onChange={(e) =>
                  setNewAgent((p) => ({ ...p, provider: e.target.value }))
                }
                className="rounded-md border border-[#E5E7EB] px-2.5 py-1.5 text-xs"
              />
              <input
                type="text"
                placeholder="default_model"
                value={newAgent.default_model}
                onChange={(e) =>
                  setNewAgent((p) => ({ ...p, default_model: e.target.value }))
                }
                className="rounded-md border border-[#E5E7EB] px-2.5 py-1.5 text-xs"
              />
              <input
                type="text"
                placeholder="default_effort (e.g. medium)"
                value={newAgent.default_effort}
                onChange={(e) =>
                  setNewAgent((p) => ({ ...p, default_effort: e.target.value }))
                }
                className="rounded-md border border-[#E5E7EB] px-2.5 py-1.5 text-xs"
              />
              <input
                type="text"
                placeholder="Allowed models (blank = inherit enabled catalog)"
                value={newAgent.allowed_models_text}
                onChange={(e) =>
                  setNewAgent((p) => ({
                    ...p,
                    allowed_models_text: e.target.value,
                  }))
                }
                className="rounded-md border border-[#E5E7EB] px-2.5 py-1.5 text-xs"
              />
            </div>
            <div className="mt-3 flex items-center justify-between">
              <label className="flex items-center gap-2 text-xs text-[#111827]">
                <input
                  type="checkbox"
                  checked={newAgent.enabled}
                  onChange={(e) =>
                    setNewAgent((p) => ({ ...p, enabled: e.target.checked }))
                  }
                />
                Enabled
              </label>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => setShowAddAgent(false)}
                  className="rounded-md border border-[#E5E7EB] px-3 py-1.5 text-xs text-[#6B7280]"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="rounded-md bg-[#111827] px-3 py-1.5 text-xs font-medium text-white"
                >
                  Create Agent
                </button>
              </div>
            </div>
          </form>
        )}

        {/* Agents Table */}
        <section className="overflow-hidden rounded-lg border border-[#E5E7EB] bg-white">
          <div className="border-b border-[#E5E7EB] px-4 py-3">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
              Agents Registry ({agents.length})
            </h2>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-[#E5E7EB] bg-[#F7F8FA] text-[11px] font-medium text-[#6B7280]">
                  <th className="px-4 py-2.5">Agent ID</th>
                  <th className="px-4 py-2.5">Runtime / Provider</th>
                  <th className="px-4 py-2.5">Enabled</th>
                  <th className="px-4 py-2.5">Default Model</th>
                  <th className="px-4 py-2.5">Default Effort</th>
                  <th className="px-4 py-2.5">Allowed Models</th>
                  <th className="px-4 py-2.5 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#E5E7EB]">
                {agents.length === 0 ? (
                  <tr>
                    <td
                      colSpan={7}
                      className="px-4 py-6 text-center text-xs text-[#6B7280]"
                    >
                      No agents configured.
                    </td>
                  </tr>
                ) : (
                  agents.map((agent) => (
                    <tr key={agent.agent_id} className="hover:bg-[#F7F8FA]/60">
                      <td className="px-4 py-2.5 font-mono font-medium text-[#111827]">
                        {catalog.length === 0 || catalog.some((item) => item.id === agent.agent_id) ? (
                          agent.agent_id
                        ) : (
                          <span className="text-amber-700">
                            {agent.agent_id} <strong>Orphaned: missing from YAML catalog</strong>
                          </span>
                        )}
                      </td>
                      <td className="px-4 py-2.5 text-[#6B7280]">
                        {agent.runtime} / {agent.provider}
                      </td>
                      <td className="px-4 py-2.5">
                        <button
                          type="button"
                          role="switch"
                          aria-checked={agent.enabled}
                          onClick={() =>
                            handleAgentField(
                              agent.agent_id,
                              'enabled',
                              !agent.enabled,
                            )
                          }
                          className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer rounded-full border transition-colors ${
                            agent.enabled
                              ? 'border-emerald-600 bg-emerald-500'
                              : 'border-gray-300 bg-gray-200'
                          }`}
                        >
                          <span
                            className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
                              agent.enabled ? 'translate-x-4' : 'translate-x-0.5'
                            }`}
                          />
                        </button>
                      </td>
                      <td className="px-4 py-2.5">
                        <input
                          type="text"
                          value={agent.default_model}
                          onChange={(e) =>
                            handleAgentField(
                              agent.agent_id,
                              'default_model',
                              e.target.value,
                            )
                          }
                          className="w-40 rounded border border-[#E5E7EB] bg-white px-2 py-1 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                        />
                      </td>
                      <td className="px-4 py-2.5">
                        <select
                          value={agent.default_effort}
                          onChange={(e) =>
                            handleAgentField(
                              agent.agent_id,
                              'default_effort',
                              e.target.value,
                            )
                          }
                          className="rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                        >
                          <option value="">(default)</option>
                          <option value="low">low</option>
                          <option value="medium">medium</option>
                          <option value="high">high</option>
                          <option value="xhigh">xhigh</option>
                        </select>
                      </td>
                      <td className="px-4 py-2.5">
                        <input
                          type="text"
                          placeholder="Blank = inherit enabled catalog"
                          aria-label={`Allowed models for ${agent.agent_id}`}
                          value={agent.allowed_models_text}
                          onChange={(e) =>
                            handleAgentField(
                              agent.agent_id,
                              'allowed_models_text',
                              e.target.value,
                            )
                          }
                          className="w-56 rounded border border-[#E5E7EB] bg-white px-2 py-1 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                        />
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            disabled={savingAgentId === agent.agent_id}
                            onClick={() => void handleSaveAgent(agent)}
                            className="inline-flex items-center gap-1 rounded border border-[#E5E7EB] bg-white px-2.5 py-1 text-xs font-medium text-[#111827] hover:bg-[#F7F8FA] disabled:opacity-50"
                          >
                            <Save className="h-3 w-3" />
                            <span>
                              {savingAgentId === agent.agent_id ? 'Saving' : 'Save'}
                            </span>
                          </button>
                          {catalog.length > 0 && !catalog.some((item) => item.id === agent.agent_id) && (
                            <button
                              type="button"
                              disabled={savingAgentId === agent.agent_id}
                              onClick={() => void handleDeleteAgent(agent.agent_id)}
                              className="inline-flex items-center gap-1 rounded border border-red-200 bg-red-50 px-2.5 py-1 text-xs font-medium text-red-700 hover:bg-red-100 disabled:opacity-50"
                            >
                              <Trash2 className="h-3 w-3" />
                              <span>Remove</span>
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>

        <RuntimeModelsEditor models={runtimeModels} onReload={loadData} />

        {/* Role Routing Table */}
        <section className="overflow-hidden rounded-lg border border-[#E5E7EB] bg-white">
          <div className="border-b border-[#E5E7EB] px-4 py-3">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
              Role Routing ({routings.length})
            </h2>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-[#E5E7EB] bg-[#F7F8FA] text-[11px] font-medium text-[#6B7280]">
                  <th className="px-4 py-2.5">Role</th>
                  <th className="px-4 py-2.5">Phase</th>
                  <th className="px-4 py-2.5">Default Agent</th>
                  <th className="px-4 py-2.5 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#E5E7EB]">
                {routings.map((r) => {
                  const key = `${r.role}:${r.phase}`;
                  return (
                    <tr key={key} className="hover:bg-[#F7F8FA]/60">
                      <td className="px-4 py-2.5 font-mono font-medium text-[#111827]">
                        {r.role}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-[#6B7280]">
                        {r.phase}
                      </td>
                      <td className="px-4 py-2.5">
                        <input
                          type="text"
                          value={r.default_agent}
                          onChange={(e) =>
                            handleRoutingChange(r.role, r.phase, e.target.value)
                          }
                          className="w-56 rounded border border-[#E5E7EB] bg-white px-2 py-1 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                        />
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        <button
                          type="button"
                          disabled={savingRoutingKey === key}
                          onClick={() => void handleSaveRouting(r)}
                          className="inline-flex items-center gap-1 rounded border border-[#E5E7EB] bg-white px-2.5 py-1 text-xs font-medium text-[#111827] hover:bg-[#F7F8FA] disabled:opacity-50"
                        >
                          <Save className="h-3 w-3" />
                          <span>
                            {savingRoutingKey === key ? 'Saving' : 'Save'}
                          </span>
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <form
            onSubmit={handleCreateRouting}
            className="flex flex-wrap items-center gap-2 border-t border-[#E5E7EB] bg-[#F7F8FA] px-4 py-3"
          >
            <input
              type="text"
              placeholder="role (e.g. dev)"
              value={newRouting.role}
              onChange={(e) =>
                setNewRouting((p) => ({ ...p, role: e.target.value }))
              }
              className="rounded border border-[#E5E7EB] bg-white px-2.5 py-1 text-xs"
            />
            <input
              type="text"
              placeholder="phase (e.g. dev.code)"
              value={newRouting.phase}
              onChange={(e) =>
                setNewRouting((p) => ({ ...p, phase: e.target.value }))
              }
              className="rounded border border-[#E5E7EB] bg-white px-2.5 py-1 text-xs"
            />
            <input
              type="text"
              placeholder="default_agent"
              value={newRouting.default_agent}
              onChange={(e) =>
                setNewRouting((p) => ({ ...p, default_agent: e.target.value }))
              }
              className="rounded border border-[#E5E7EB] bg-white px-2.5 py-1 text-xs"
            />
            <button
              type="submit"
              className="inline-flex items-center gap-1 rounded bg-[#111827] px-3 py-1 text-xs font-medium text-white hover:bg-black"
            >
              <Plus className="h-3 w-3" />
              <span>Add Routing</span>
            </button>
          </form>
        </section>

        {/* Routing Matrix Section */}
        <section className="overflow-hidden rounded-lg border border-[#E5E7EB] bg-white">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E5E7EB] px-4 py-3">
            <div>
              <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">
                Routing Matrix ({filteredMatrixEntries.length}
                {filteredMatrixEntries.length !== matrixEntries.length
                  ? ` / ${matrixEntries.length}`
                  : ''}
                )
              </h2>
              <p className="mt-0.5 text-[11px] text-[#6B7280]">
                Entries sharing the same priority rotate deterministically by{' '}
                <code className="rounded bg-[#F7F8FA] px-1 font-mono text-[#111827]">
                  task_id
                </code>
                , while lower priority numbers are always preferred first.
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <select
                aria-label="Filter by role and phase"
                value={filterRolePhase}
                onChange={(e) => setFilterRolePhase(e.target.value)}
                className="rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs text-[#111827]"
              >
                <option value="all">All Role / Phase</option>
                {rolePhaseOptions.map((rp) => (
                  <option key={rp} value={rp}>
                    {rp}
                  </option>
                ))}
              </select>
              <select
                aria-label="Filter by worker profile"
                value={filterProfile}
                onChange={(e) => setFilterProfile(e.target.value)}
                className="rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs text-[#111827]"
              >
                <option value="all">All Profiles</option>
                {profileOptions.map((prof) => (
                  <option key={prof} value={prof}>
                    {prof}
                  </option>
                ))}
              </select>
              <select
                aria-label="Filter by task tier"
                value={filterTier}
                onChange={(e) =>
                  setFilterTier(e.target.value as 'all' | TaskTier)
                }
                className="rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs text-[#111827]"
              >
                <option value="all">All Tiers</option>
                <option value="fast">fast</option>
                <option value="standard">standard</option>
                <option value="strict">strict</option>
              </select>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-[#E5E7EB] bg-[#F7F8FA] text-[11px] font-medium text-[#6B7280]">
                  <th className="px-4 py-2.5">Role / Phase</th>
                  <th className="px-4 py-2.5">Profile</th>
                  <th className="px-4 py-2.5">Tier</th>
                  <th className="px-4 py-2.5">Preferred Model</th>
                  <th className="px-4 py-2.5">Effort</th>
                  <th className="px-4 py-2.5">Priority</th>
                  <th className="px-4 py-2.5">Quota Bucket</th>
                  <th className="px-4 py-2.5 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#E5E7EB]">
                {filteredMatrixEntries.length === 0 ? (
                  <tr>
                    <td
                      colSpan={8}
                      className="px-4 py-6 text-center text-xs text-[#6B7280]"
                    >
                      No routing matrix entries match the current filters.
                    </td>
                  </tr>
                ) : (
                  filteredMatrixEntries.map((entry) => (
                    <tr key={entry.key} className="hover:bg-[#F7F8FA]/60">
                      <td className="px-4 py-2.5 font-mono font-medium text-[#111827]">
                        {entry.role}/{entry.phase}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-[#6B7280]">
                        {entry.worker_profile}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-[#6B7280]">
                        {entry.task_tier}
                      </td>
                      <td className="px-4 py-2.5">
                        <input
                          type="text"
                          value={entry.preferred_model}
                          onChange={(e) =>
                            handleMatrixField(
                              entry.key,
                              'preferred_model',
                              e.target.value,
                            )
                          }
                          className="w-40 rounded border border-[#E5E7EB] bg-white px-2 py-1 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                        />
                      </td>
                      <td className="px-4 py-2.5">
                        <select
                          value={entry.preferred_effort}
                          onChange={(e) =>
                            handleMatrixField(
                              entry.key,
                              'preferred_effort',
                              e.target.value as EffortLevel | '',
                            )
                          }
                          className="rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                        >
                          <option value="">(default)</option>
                          <option value="low">low</option>
                          <option value="medium">medium</option>
                          <option value="high">high</option>
                          <option value="xhigh">xhigh</option>
                          <option value="max">max</option>
                        </select>
                      </td>
                      <td className="px-4 py-2.5">
                        <input
                          type="number"
                          min={0}
                          value={entry.priority}
                          onChange={(e) =>
                            handleMatrixField(
                              entry.key,
                              'priority',
                              e.target.value,
                            )
                          }
                          className="w-16 rounded border border-[#E5E7EB] bg-white px-2 py-1 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                        />
                      </td>
                      <td className="px-4 py-2.5">
                        <input
                          type="text"
                          value={entry.quota_bucket}
                          onChange={(e) =>
                            handleMatrixField(
                              entry.key,
                              'quota_bucket',
                              e.target.value,
                            )
                          }
                          className="w-28 rounded border border-[#E5E7EB] bg-white px-2 py-1 font-mono text-xs text-[#111827] focus:border-[#111827] focus:outline-none"
                        />
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            disabled={savingMatrixKey === entry.key}
                            onClick={() => void handleSaveMatrixEntry(entry)}
                            className="inline-flex items-center gap-1 rounded border border-[#E5E7EB] bg-white px-2.5 py-1 text-xs font-medium text-[#111827] hover:bg-[#F7F8FA] disabled:opacity-50"
                          >
                            <Save className="h-3 w-3" />
                            <span>
                              {savingMatrixKey === entry.key ? 'Saving' : 'Save'}
                            </span>
                          </button>
                          <button
                            type="button"
                            disabled={savingMatrixKey === entry.key}
                            onClick={() => void handleDeleteMatrixEntry(entry)}
                            className="inline-flex items-center gap-1 rounded border border-red-200 bg-red-50 px-2.5 py-1 text-xs font-medium text-red-700 hover:bg-red-100 disabled:opacity-50"
                          >
                            <Trash2 className="h-3 w-3" />
                            <span>Delete</span>
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>

          <form
            onSubmit={handleCreateMatrixEntry}
            className="flex flex-wrap items-center gap-2 border-t border-[#E5E7EB] bg-[#F7F8FA] px-4 py-3"
          >
            <input
              type="text"
              placeholder="role (e.g. dev)"
              value={newMatrixEntry.role}
              onChange={(e) =>
                setNewMatrixEntry((p) => ({ ...p, role: e.target.value }))
              }
              className="w-24 rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs"
            />
            <input
              type="text"
              placeholder="phase (e.g. code)"
              value={newMatrixEntry.phase}
              onChange={(e) =>
                setNewMatrixEntry((p) => ({ ...p, phase: e.target.value }))
              }
              className="w-24 rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs"
            />
            <input
              type="text"
              placeholder="worker_profile"
              value={newMatrixEntry.worker_profile}
              onChange={(e) =>
                setNewMatrixEntry((p) => ({
                  ...p,
                  worker_profile: e.target.value,
                }))
              }
              className="w-28 rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs"
            />
            <select
              value={newMatrixEntry.task_tier}
              onChange={(e) =>
                setNewMatrixEntry((p) => ({
                  ...p,
                  task_tier: e.target.value as TaskTier,
                }))
              }
              className="rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs"
            >
              <option value="fast">fast</option>
              <option value="standard">standard</option>
              <option value="strict">strict</option>
            </select>
            <input
              type="text"
              placeholder="preferred_model"
              value={newMatrixEntry.preferred_model}
              onChange={(e) =>
                setNewMatrixEntry((p) => ({
                  ...p,
                  preferred_model: e.target.value,
                }))
              }
              className="w-40 rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs"
            />
            <select
              value={newMatrixEntry.preferred_effort}
              onChange={(e) =>
                setNewMatrixEntry((p) => ({
                  ...p,
                  preferred_effort: e.target.value as EffortLevel | '',
                }))
              }
              className="rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs"
            >
              <option value="">(default)</option>
              <option value="low">low</option>
              <option value="medium">medium</option>
              <option value="high">high</option>
              <option value="xhigh">xhigh</option>
              <option value="max">max</option>
            </select>
            <input
              type="number"
              min={0}
              placeholder="priority"
              value={newMatrixEntry.priority}
              onChange={(e) =>
                setNewMatrixEntry((p) => ({ ...p, priority: e.target.value }))
              }
              className="w-16 rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs"
            />
            <input
              type="text"
              placeholder="quota_bucket"
              value={newMatrixEntry.quota_bucket}
              onChange={(e) =>
                setNewMatrixEntry((p) => ({
                  ...p,
                  quota_bucket: e.target.value,
                }))
              }
              className="w-28 rounded border border-[#E5E7EB] bg-white px-2 py-1 text-xs"
            />
            <button
              type="submit"
              disabled={savingMatrixKey === 'new'}
              className="inline-flex items-center gap-1 rounded bg-[#111827] px-3 py-1 text-xs font-medium text-white hover:bg-black disabled:opacity-50"
            >
              <Plus className="h-3 w-3" />
              <span>{savingMatrixKey === 'new' ? 'Adding' : 'Add Entry'}</span>
            </button>
          </form>
        </section>
      </div>
    </div>
  );
}


type RuntimeModelDraft = UpsertRuntimeModelPayload & { effortsText: string };
const emptyRuntimeModel: RuntimeModelDraft = {
  runtime: 'codex', model: '', provider: 'openai', quota_bucket: 'openai',
  supported_efforts: [], effortsText: 'low, medium, high, xhigh', enabled: true,
};

function RuntimeModelsEditor({ models, onReload }: {
  models: RuntimeModelConfig[];
  onReload: () => Promise<void>;
}) {
  const [drafts, setDrafts] = useState<RuntimeModelDraft[]>([]);
  const [newModel, setNewModel] = useState<RuntimeModelDraft>({ ...emptyRuntimeModel });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  useEffect(() => {
    setDrafts(models.map((model) => ({ ...model, effortsText: model.supported_efforts.join(', ') })));
  }, [models]);

  const save = async (draft: RuntimeModelDraft, creating = false) => {
    setError(''); setNotice(''); setBusy(true);
    try {
      const efforts = draft.effortsText.split(',').map((effort) => effort.trim()).filter(Boolean);
      const levels: string[] = ['low', 'medium', 'high', 'xhigh', 'max'];
      if (efforts.some((effort) => !levels.includes(effort)) || new Set(efforts).size !== efforts.length) {
        throw new Error('Efforts must be unique values: low, medium, high, xhigh, max. Leave blank for no effort support.');
      }
      await upsertRuntimeModel({ runtime: draft.runtime.trim(), model: draft.model.trim(),
        provider: draft.provider.trim(), quota_bucket: draft.quota_bucket.trim(),
        supported_efforts: efforts as EffortLevel[], enabled: draft.enabled });
      if (creating) setNewModel({ ...emptyRuntimeModel });
      setNotice(`Saved ${draft.runtime} / ${draft.model}.`);
      await onReload();
    } catch (err) { setError((err as Error).message || 'Failed to save runtime model.'); }
    finally { setBusy(false); }
  };
  const remove = async (draft: RuntimeModelDraft) => {
    if (!window.confirm(`Delete ${draft.runtime} / ${draft.model}? Existing assignments using this model may be blocked.`)) return;
    setError(''); setNotice(''); setBusy(true);
    try {
      await deleteRuntimeModel(draft.runtime, draft.model);
      setNotice(`Deleted ${draft.runtime} / ${draft.model}.`);
      await onReload();
    } catch (err) { setError((err as Error).message || 'Failed to delete runtime model.'); }
    finally { setBusy(false); }
  };
  const fields = (draft: RuntimeModelDraft, update: (next: RuntimeModelDraft) => void, creating: boolean) => (
    <>
      {(['runtime', 'model', 'provider', 'quota_bucket', 'effortsText'] as const).map((field) => (
        <td key={field} className="px-3 py-2">
          <input aria-label={`${field} for ${creating ? 'new runtime model' : `${draft.runtime}/${draft.model}`}`}
            placeholder={field === 'effortsText' ? 'Blank = no efforts' : field}
            value={draft[field]} disabled={busy || (!creating && (field === 'runtime' || field === 'model'))}
            onChange={(e) => update({ ...draft, [field]: e.target.value })}
            className="w-full min-w-24 rounded border border-[#E5E7EB] px-2 py-1 font-mono text-xs disabled:bg-[#F7F8FA]" />
        </td>
      ))}
      <td className="px-3 py-2"><input type="checkbox" aria-label={`Enabled for ${creating ? 'new runtime model' : `${draft.runtime}/${draft.model}`}`}
        checked={draft.enabled} disabled={busy} onChange={(e) => update({ ...draft, enabled: e.target.checked })} /></td>
    </>
  );
  return (
    <section className="overflow-hidden rounded-lg border border-[#E5E7EB] bg-white">
      <div className="border-b border-[#E5E7EB] px-4 py-3">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-[#6B7280]">Runtime Models ({models.length})</h2>
        <p className="mt-1 text-xs text-[#6B7280]">Agents with blank Allowed Models inherit enabled entries for their runtime and provider. Explicit lists restrict this catalog.</p>
      </div>
      {error && <p role="alert" className="px-4 py-2 text-xs text-red-700">{error}</p>}
      {notice && <p role="status" className="px-4 py-2 text-xs text-green-700">{notice}</p>}
      <div className="overflow-x-auto"><table className="w-full text-left text-xs">
        <thead className="bg-[#F7F8FA] text-[#6B7280]"><tr>
          {['Runtime', 'Model', 'Provider', 'Quota Bucket', 'Efforts (comma-separated)', 'Enabled', 'Actions'].map((label) => <th key={label} className="px-3 py-2">{label}</th>)}
        </tr></thead>
        <tbody className="divide-y divide-[#E5E7EB]">
          {drafts.length === 0 && <tr><td colSpan={7} className="px-4 py-5 text-[#6B7280]">No runtime models configured.</td></tr>}
          {drafts.map((draft, index) => <tr key={`${draft.runtime}:${draft.model}`}>
            {fields(draft, (next) => setDrafts((prev) => prev.map((item, i) => i === index ? next : item)), false)}
            <td className="whitespace-nowrap px-3 py-2">
              <button type="button" disabled={busy} onClick={() => void save(draft)} className="mr-2 rounded border px-2 py-1 disabled:opacity-50">Save</button>
              <button type="button" disabled={busy} onClick={() => void remove(draft)} className="rounded border border-red-200 px-2 py-1 text-red-700 disabled:opacity-50">Delete</button>
            </td>
          </tr>)}
          <tr className="bg-[#F7F8FA]">{fields(newModel, setNewModel, true)}
            <td className="px-3 py-2"><button type="button" disabled={busy || !newModel.runtime.trim() || !newModel.model.trim() || !newModel.provider.trim() || !newModel.quota_bucket.trim()}
              onClick={() => void save(newModel, true)} className="whitespace-nowrap rounded bg-[#111827] px-3 py-1 text-white disabled:opacity-50">Add Model</button></td>
          </tr>
        </tbody>
      </table></div>
    </section>
  );
}
