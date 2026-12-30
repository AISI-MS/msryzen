export type RunStatus =
  | "pending"
  | "queued"
  | "running"
  | "completed"
  | "success"
  | "error"
  | "cancelled";

export type RunInput = {
  path: string;
  parent_run: string | null;
};

export type RunOutput = {
  path: string;
  kind: string;
  type?: string;
  bytes?: number | null;
  role?: string | null;
};

export type RunNode = {
  run_id: string;
  tool: string;
  version?: string | null;
  category?: string | null;
  tool_source?: "builtin" | "user" | null;
  label?: string | null;
  mode?: "foreground" | "background";
  batch_id?: string | null;
  parent_run?: string | null;
  status: RunStatus;
  exit_code?: number | null;
  error_code?: string | null;
  error_message?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_s?: number | null;
  elapsed_s?: number | null;
  params?: Record<string, unknown>;
  inputs?: Record<string, RunInput[]>;
  outputs?: RunOutput[];
  command?: string[] | string | null;
  log?: string | null;
  log_tail?: string | null;
};

export type RunEdge = {
  source: string;
  target: string;
  input: string;
};

export type LineageGraph = {
  nodes: RunNode[];
  edges: RunEdge[];
};

export type RunNodeBadgeTone = "accent" | "neutral" | "muted" | "danger";

export type RunNodeBadge = {
  label: string;
  tone: RunNodeBadgeTone;
  title?: string;
};

export type RunHighlightOverlay = {
  emphasizedRunIds: ReadonlySet<string>;
  dimmedRunIds: ReadonlySet<string>;
  keyRunIds?: ReadonlySet<string>;
  nodeBadges?: ReadonlyMap<string, RunNodeBadge>;
};

export type BackgroundJobEntry = {
  job_id: string;
  kind: "tool_run" | "tool_batch";
  tool: string;
  status: string;
  started_at: string;
  notified: boolean;
};

export type ActiveToolRun = {
  runId: string;
  tool: string;
  kind: string;
  startedAt: string;
};

export type RubricStatus =
  | "active"
  | "satisfied"
  | "needs_revision"
  | "max_iterations_reached"
  | "failed"
  | "grader_error";

export type FilePreviewResponse = {
  path: string;
  content: string;
  truncated: boolean;
  total_bytes: number;
  returned_bytes: number;
  is_binary: boolean;
};
