export interface PhaseAssignment {
  agent: string;
  model?: string | null;
  effort?: string | null;
}

export interface TaskSummary {
  task_id: string;
  title: string;
  status: string;
  repository: string;
  branch: string | null;
  base_sha: string | null;
  requested_effort: string;
  risk_level: string;
  priority: number;
  parent_task_id: string | null;
  depends_on: string[];
  dependencies_met: boolean;
  allowed_write_paths: string[];
  created_at: number;
  updated_at: number;
  phase_assignments: Record<string, PhaseAssignment>;
}

export interface DispatchBannerDetail {
  dispatch_id: string;
  role: string;
  phase: string;
  status: string;
  round_number: number | null;
  input_sha: string | null;
  result_sha: string | null;
  deadline: number;
  detail: string;
  error_code?: string | null;
}

export interface TaskErrorInfo {
  code: string;
  category: string;
  title: string;
  description: string;
  recommended_action: string;
  raw_detail: string | null;
}

export interface CISummary {
  pr_number: number;
  head_sha: string;
  verdict: string;
  repair_heads: number;
  pr_checked_at: number | null;
  latest_observation_reason: string | null;
  latest_observation_at: string | null;
}

export interface TaskDetail {
  task_id: string;
  title: string;
  description: string;
  acceptance_criteria: string[];
  definition_of_done: string;
  repository: string;
  branch: string | null;
  base_sha: string | null;
  current_head_sha: string | null;
  requested_effort: string;
  risk_level: string;
  require_verified_effort: boolean;
  max_review_rounds: number;
  completed_review_rounds: number;
  status: string;
  priority: number;
  parent_task_id: string | null;
  depends_on: string[];
  context_paths: string[];
  allowed_write_paths: string[];
  phase_assignments: Record<string, PhaseAssignment>;
  created_at: number;
  updated_at: number;
  synthetic: boolean;
  latest_dispatch: DispatchBannerDetail | null;
  ci_summary: CISummary | null;
  error_info: TaskErrorInfo | null;
}

export interface CreateTaskPayload {
  task_id: string;
  title: string;
  description: string;
  acceptance_criteria: string[];
  definition_of_done: string;
  repository: string;
  requested_effort: string;
  risk_level: string;
  require_verified_effort?: boolean;
  context_paths: string[];
  allowed_write_paths?: string[] | null;
  parent_task_id?: string | null;
  depends_on?: string[];
  priority?: number;
  branch?: string | null;
  base_sha?: string | null;
  authorize?: boolean;
  allow_protected_paths?: boolean;
  phase_assignments?: Record<string, PhaseAssignment> | null;
}

export interface UpdateTaskPayload {
  title?: string;
  description?: string;
  acceptance_criteria?: string[];
  definition_of_done?: string;
  requested_effort?: string;
  risk_level?: string;
  context_paths?: string[];
  allowed_write_paths?: string[];
  priority?: number;
  authorize?: boolean;
  allow_protected_paths?: boolean;
  phase_assignments?: Record<string, PhaseAssignment> | null;
}

export interface AgentConfig {
  agent_id: string;
  runtime: string;
  provider: string;
  default_model: string;
  default_effort: string | null;
  allowed_models: string[];
  enabled: boolean;
  updated_at: number;
}

export interface AgentCatalogEntry {
  id: string;
  runtime: string;
  allowed_models: string[] | null;
  allowed_providers: string[] | null;
}

export interface UpsertAgentPayload {
  agent_id: string;
  runtime: string;
  provider: string;
  default_model: string;
  allowed_models: string[];
  default_effort: string | null;
  enabled: boolean;
}

export interface RoleRoutingConfig {
  role: string;
  phase: string;
  default_agent: string;
  updated_at: number;
}

export interface UpsertRoleRoutingPayload {
  role: string;
  phase: string;
  default_agent: string;
}

export type TaskTier = 'fast' | 'standard' | 'strict';
export type EffortLevel = 'low' | 'medium' | 'high' | 'xhigh' | 'max';

export interface RoutingMatrixEntry {
  role: string;
  phase: string;
  worker_profile: string;
  task_tier: TaskTier;
  preferred_model: string;
  preferred_effort: EffortLevel | null;
  priority: number;
  quota_bucket: string;
  updated_at: number;
}

export interface UpsertRoutingMatrixPayload {
  role: string;
  phase: string;
  worker_profile: string;
  task_tier: TaskTier;
  preferred_model: string;
  preferred_effort: EffortLevel | null;
  priority: number;
  quota_bucket: string;
}

export interface DeleteRoutingMatrixPayload {
  role: string;
  phase: string;
  worker_profile: string;
  task_tier: TaskTier;
  preferred_model: string;
}

export interface TelegramSettings {
  enabled: boolean;
  chat_id: string;
  events: string[];
  bot_token_status: string;
}

export interface UpdateTelegramSettingsPayload {
  enabled: boolean;
  chat_id: string;
  events: string[];
}

export interface TelegramTestResult {
  sent: boolean;
  skipped: boolean;
  error: string | null;
}

export interface TaskToastEvent {
  event_id: number;
  task_id: string;
  previous_status: string | null;
  next_status: string;
  action: string;
  sha: string | null;
  timestamp: number;
  toast: {
    level: 'info' | 'success' | 'error';
    title: string;
    message: string;
  };
}

export interface TaskLogEvent {
  task_id: string;
  line: string;
}

export type PhasePipelineStatus = 'done' | 'active' | 'failed' | 'pending';

export interface PhaseTelemetryItem {
  phase: 'prepare' | 'code' | 'test' | 'publish' | 'ci' | 'review' | string;
  status: PhasePipelineStatus;
  duration_ms: number | null;
  total_tokens: number | null;
  prompt_chars: number | null;
  outcome: string | null;
}

export interface TaskPhasesResponse {
  task_id: string;
  phases: PhaseTelemetryItem[];
  total_duration_ms: number;
  total_tokens: number;
}


export interface RuntimeModelConfig {
  runtime: string;
  model: string;
  provider: string;
  quota_bucket: string;
  supported_efforts: EffortLevel[];
  enabled: boolean;
  updated_at: number;
}

export type UpsertRuntimeModelPayload = Omit<RuntimeModelConfig, 'updated_at'>;
