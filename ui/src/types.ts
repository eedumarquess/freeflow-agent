export type Gate = "plan" | "patch" | "final";

export type GraphNodeState = "done" | "current" | "pending" | "blocked";

export interface RunMetricsSummary {
  total_duration_sec: number | null;
  loop_iters: number;
  test_failures: number;
  run_failed: number;
  total_failures: number;
}

export interface NodeMetric {
  node: string;
  count: number;
  total_duration_sec: number | null;
  avg_duration_sec: number | null;
}

export interface RunMetrics {
  run_id: string;
  status: string;
  generated_at: string;
  summary: RunMetricsSummary;
  failures: {
    test_failures: number;
    run_failed: number;
    total_failures: number;
  };
  nodes: NodeMetric[];
  has_node_telemetry: boolean;
}

export interface ApprovalEvent {
  gate: Gate;
  approved?: boolean;
  approved_at: string;
  approver: string;
  note?: string;
}

export interface RunData {
  run_id: string;
  status: string;
  created_at?: string;
  updated_at?: string;
  failure_reason?: string;
  approvals?: ApprovalEvent[];
  commands?: Array<{
    command?: string[] | string;
    exit_code?: number;
    stdout?: string;
    stderr?: string;
    started_at?: string;
    finished_at?: string;
  }>;
  context?: {
    current_diff?: string;
  };
  edits?: {
    patch_text?: string;
    patch_note?: string;
    applied_diff?: string;
  };
  approvals_state?: {
    pending_gate?: Gate | null;
  };
  status_meta?: {
    last_node?: string | null;
    message?: string;
  };
  metrics_summary?: Partial<RunMetricsSummary>;
  pr?: PullRequestInfo;
  pr_error?: string;
  test_results?: { exit_code: number; stdout: string; stderr: string } | null;
}

/** What GET /runs/{id}/activity answers about the background work of a run. */
export interface Activity {
  running: boolean;
  node: string | null;
  node_started_at: string | null;
  started_at: string | null;
  error: string | null;
}

export interface ChangeRequestFields {
  objective: string;
  scope: string;
  out_of_scope: string;
  definition_of_done: string;
  risks: string;
}

export interface PullRequestInfo {
  url: string;
  branch?: string;
  base?: string;
  draft?: boolean;
  commit?: string;
  created_at?: string;
}

export interface Project {
  id: string;
  name: string;
  has_python: boolean;
  configured: boolean;
}

export interface AiChoice {
  provider: string;
  model: string;
}

export interface LlmSettings extends AiChoice {
  enabled: boolean;
}

export interface Blocker {
  code: string;
  message: string;
  files?: string[];
}

export interface ProjectStatus {
  id: string;
  branch: string | null;
  write_roots: string[];
  test_command: string[] | null;
  llm: (LlmSettings & { has_api_key: boolean }) | null;
  github_enabled: boolean;
  blockers: Blocker[];
  test_env_warning?: "pytest_missing";
}

export interface OllamaModels {
  running: boolean;
  models: string[];
}

export interface GraphNode {
  id: string;
  status: GraphNodeState;
}

export interface RunGraph {
  run_id: string;
  status: string;
  nodes: GraphNode[];
}
