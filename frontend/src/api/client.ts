import type {
  AgentCatalogEntry,
  AgentConfig,
  RuntimeModelConfig,
  UpsertRuntimeModelPayload,
  CreateTaskPayload,
  RoleRoutingConfig,
  TaskDetail,
  TaskLogEvent,
  TaskPhasesResponse,
  TaskSummary,
  TaskToastEvent,
  TelegramSettings,
  TelegramTestResult,
  UpdateTaskPayload,
  UpdateTelegramSettingsPayload,
  UpsertAgentPayload,
  UpsertRoleRoutingPayload,
} from '../types/api';

const AUTH_STORAGE_KEY = 'aw_admin_basic_auth';

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

export function getStoredAuthToken(): string | null {
  try {
    return sessionStorage.getItem(AUTH_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function setStoredAuthCredentials(username: string, password: string): string {
  const bytes = new TextEncoder().encode(`${username}:${password}`);
  let binary = '';
  for (const byte of bytes) {
    binary += String.fromCharCode(byte);
  }
  const encoded = btoa(binary);
  try {
    sessionStorage.setItem(AUTH_STORAGE_KEY, encoded);
  } catch {
    // Ignore storage quota errors
  }
  return encoded;
}

export function clearStoredAuthCredentials(): void {
  try {
    sessionStorage.removeItem(AUTH_STORAGE_KEY);
  } catch {
    // Ignore storage errors
  }
}

function buildAuthHeaders(extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { ...extra };
  const token = getStoredAuthToken();
  if (token) {
    headers.Authorization = `Basic ${token}`;
  }
  return headers;
}

let onUnauthorizedCallback: (() => void) | null = null;

export function setOnUnauthorizedHandler(handler: (() => void) | null): void {
  onUnauthorizedCallback = handler;
}

async function requestJson<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = buildAuthHeaders({
    Accept: 'application/json',
    ...(init.body ? { 'Content-Type': 'application/json' } : {}),
    ...(init.headers as Record<string, string> | undefined),
  });

  const response = await fetch(path, {
    ...init,
    headers,
    credentials: 'same-origin',
  });

  if (response.status === 401) {
    onUnauthorizedCallback?.();
    throw new ApiError(401, 'Authentication required');
  }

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
    throw new ApiError(response.status, detail);
  }

  return parsed as T;
}

export async function checkHealth(): Promise<boolean> {
  try {
    const res = await fetch('/healthz', { cache: 'no-store' });
    if (!res.ok) return false;
    const data = (await res.json()) as { status?: string };
    return data.status === 'ok';
  } catch {
    return false;
  }
}

export async function listTasks(params?: {
  status?: string;
  repository?: string;
}): Promise<TaskSummary[]> {
  const query = new URLSearchParams();
  if (params?.status) query.set('status', params.status);
  if (params?.repository) query.set('repository', params.repository);
  const qs = query.toString();
  const data = await requestJson<{ tasks: TaskSummary[] }>(
    `/api/tasks${qs ? `?${qs}` : ''}`,
  );
  return data.tasks;
}

export async function getTaskDetail(taskId: string): Promise<TaskDetail> {
  const data = await requestJson<{ task: TaskDetail }>(
    `/api/tasks/${encodeURIComponent(taskId)}`,
  );
  return data.task;
}

export async function getTaskPhases(
  taskId: string,
): Promise<TaskPhasesResponse> {
  return requestJson<TaskPhasesResponse>(
    `/api/tasks/${encodeURIComponent(taskId)}/phases`,
  );
}

export async function createTask(payload: CreateTaskPayload): Promise<TaskSummary> {
  const data = await requestJson<{ task: TaskSummary }>('/api/tasks', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  return data.task;
}

export async function updateTask(
  taskId: string,
  payload: UpdateTaskPayload,
): Promise<TaskSummary> {
  const data = await requestJson<{ task: TaskSummary }>(
    `/api/tasks/${encodeURIComponent(taskId)}`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload),
    },
  );
  return data.task;
}

export async function authorizeTask(taskId: string): Promise<TaskSummary> {
  const data = await requestJson<{ task: TaskSummary }>(
    `/api/tasks/${encodeURIComponent(taskId)}/authorize`,
    {
      method: 'POST',
      body: JSON.stringify({}),
    },
  );
  return data.task;
}

export async function reopenTask(
  taskId: string,
  reason: string,
): Promise<TaskSummary> {
  const data = await requestJson<{ task: TaskSummary }>(
    `/api/tasks/${encodeURIComponent(taskId)}/reopen`,
    {
      method: 'POST',
      body: JSON.stringify({ reason }),
    },
  );
  return data.task;
}

export async function resumeTask(
  taskId: string,
  payload: {
    resume_mode: 'resume_code' | 'retry_publish' | 'extra_review_round';
    reason: string;
    add_allowed_write_paths?: string[];
    phase_assignments?: Record<string, Record<string, string | null>>;
    owner_confirmed_protected_paths?: boolean;
    owner_confirmed_extra_review?: boolean;
  },
): Promise<TaskSummary> {
  const data = await requestJson<{ task: TaskSummary }>(
    `/api/tasks/${encodeURIComponent(taskId)}/resume`,
    { method: 'POST', body: JSON.stringify(payload) },
  );
  return data.task;
}

export async function listAgents(): Promise<AgentConfig[]> {
  const data = await requestJson<{ agents: AgentConfig[] }>('/api/agents');
  return data.agents;
}

export async function listAgentCatalog(): Promise<AgentCatalogEntry[]> {
  const data = await requestJson<{ agents: AgentCatalogEntry[] }>(
    '/api/agent-catalog',
  );
  return data.agents;
}

export async function upsertAgent(payload: UpsertAgentPayload): Promise<AgentConfig> {
  const data = await requestJson<{ agent: AgentConfig }>('/api/agents', {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
  return data.agent;
}

export async function deleteAgent(agentId: string): Promise<void> {
  await requestJson<{ deleted: boolean; agent_id: string }>(
    `/api/agents/${encodeURIComponent(agentId)}`,
    { method: 'DELETE' },
  );
}

export async function listRoleRouting(): Promise<RoleRoutingConfig[]> {
  const data = await requestJson<{ role_routing: RoleRoutingConfig[] }>(
    '/api/role-routing',
  );
  return data.role_routing;
}

export async function upsertRoleRouting(
  payload: UpsertRoleRoutingPayload,
): Promise<RoleRoutingConfig> {
  const data = await requestJson<{ role_routing: RoleRoutingConfig }>(
    '/api/role-routing',
    {
      method: 'PUT',
      body: JSON.stringify(payload),
    },
  );
  return data.role_routing;
}

export async function getTelegramSettings(): Promise<TelegramSettings> {
  const data = await requestJson<{ telegram: TelegramSettings }>(
    '/api/settings/telegram',
  );
  return data.telegram;
}

export async function updateTelegramSettings(
  payload: UpdateTelegramSettingsPayload,
): Promise<TelegramSettings> {
  const data = await requestJson<{ telegram: TelegramSettings }>(
    '/api/settings/telegram',
    {
      method: 'PUT',
      body: JSON.stringify(payload),
    },
  );
  return data.telegram;
}

export async function sendTelegramTest(): Promise<TelegramTestResult> {
  const headers = buildAuthHeaders({
    Accept: 'application/json',
    'Content-Type': 'application/json',
  });
  const response = await fetch('/api/settings/telegram/test', {
    method: 'POST',
    headers,
    credentials: 'same-origin',
  });

  if (response.status === 401) {
    onUnauthorizedCallback?.();
    throw new ApiError(401, 'Authentication required');
  }

  const data = (await response.json()) as TelegramTestResult;
  return data;
}

interface SseSubscriptionOptions<T> {
  url: string;
  eventName: string;
  onEvent: (payload: T, eventId: string | null) => void;
  onConnectionChange?: (connected: boolean) => void;
  getLastEventId?: () => string | null;
}

export function subscribeSseStream<T>(
  options: SseSubscriptionOptions<T>,
): () => void {
  const controller = new AbortController();
  let stopped = false;

  const connect = async () => {
    while (!stopped && !controller.signal.aborted) {
      try {
        const lastId = options.getLastEventId?.();
        const headers = buildAuthHeaders({
          Accept: 'text/event-stream',
          ...(lastId ? { 'Last-Event-ID': lastId } : {}),
        });

        const response = await fetch(options.url, {
          headers,
          credentials: 'same-origin',
          signal: controller.signal,
        });

        if (response.status === 401) {
          options.onConnectionChange?.(false);
          onUnauthorizedCallback?.();
          await delay(3000, controller.signal);
          continue;
        }

        if (!response.ok || !response.body) {
          options.onConnectionChange?.(false);
          await delay(2500, controller.signal);
          continue;
        }

        options.onConnectionChange?.(true);

        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';

        while (!stopped && !controller.signal.aborted) {
          const { done, value } = await reader.read();
          if (done) break;

          buffer += decoder.decode(value, { stream: true });
          const frames = buffer.split('\n\n');
          buffer = frames.pop() ?? '';

          for (const frame of frames) {
            if (!frame.trim() || frame.startsWith(':')) continue;
            let eventType = 'message';
            let eventId: string | null = null;
            const dataLines: string[] = [];

            for (const rawLine of frame.split('\n')) {
              const line = rawLine.replace(/\r$/, '');
              if (line.startsWith('event:')) {
                eventType = line.slice(6).trim();
              } else if (line.startsWith('id:')) {
                eventId = line.slice(3).trim();
              } else if (line.startsWith('data:')) {
                dataLines.push(line.slice(5).trimStart());
              }
            }

            if (eventType === options.eventName && dataLines.length > 0) {
              try {
                const parsed = JSON.parse(dataLines.join('\n')) as T;
                options.onEvent(parsed, eventId);
              } catch {
                // Ignore malformed JSON frame
              }
            }
          }
        }
      } catch (err) {
        if ((err as Error).name === 'AbortError' || stopped) break;
        options.onConnectionChange?.(false);
      }

      if (!stopped && !controller.signal.aborted) {
        await delay(2000, controller.signal);
      }
    }
  };

  void connect();

  return () => {
    stopped = true;
    controller.abort();
  };
}

function delay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const timer = setTimeout(resolve, ms);
    signal.addEventListener(
      'abort',
      () => {
        clearTimeout(timer);
        resolve();
      },
      { once: true },
    );
  });
}

export function subscribeTaskEvents(
  onEvent: (event: TaskToastEvent) => void,
  onConnectionChange?: (connected: boolean) => void,
): () => void {
  let lastEventId: string | null = null;
  return subscribeSseStream<TaskToastEvent>({
    url: '/api/events/stream',
    eventName: 'task_status',
    getLastEventId: () => lastEventId,
    onEvent: (payload, eventId) => {
      if (eventId) {
        lastEventId = eventId;
      } else if (payload.event_id) {
        lastEventId = String(payload.event_id);
      }
      onEvent(payload);
    },
    onConnectionChange,
  });
}

export function subscribeTaskLogs(
  taskId: string,
  onLog: (entry: TaskLogEvent) => void,
  onConnectionChange?: (connected: boolean) => void,
): () => void {
  return subscribeSseStream<TaskLogEvent>({
    url: `/api/tasks/${encodeURIComponent(taskId)}/logs/stream`,
    eventName: 'log',
    onEvent: (payload) => onLog(payload),
    onConnectionChange,
  });
}


export async function listRuntimeModels(): Promise<RuntimeModelConfig[]> {
  const data = await requestJson<{ runtime_models: RuntimeModelConfig[] }>('/api/runtime-models');
  return data.runtime_models;
}

export async function upsertRuntimeModel(payload: UpsertRuntimeModelPayload): Promise<RuntimeModelConfig> {
  const data = await requestJson<{ runtime_model: RuntimeModelConfig }>('/api/runtime-models', {
    method: 'PUT', body: JSON.stringify(payload),
  });
  return data.runtime_model;
}

export async function deleteRuntimeModel(runtime: string, model: string): Promise<void> {
  await requestJson('/api/runtime-models', { method: 'DELETE', body: JSON.stringify({ runtime, model }) });
}
