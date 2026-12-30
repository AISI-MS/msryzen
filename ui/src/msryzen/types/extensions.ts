export type McpTransportKind = "http" | "stdio";

export type McpServerStatus = "connected" | "error" | "disabled";

export type McpToolInfo = {
  name: string;
  namespaced_name: string;
  description: string;
  read_only_hint: boolean | null;
  destructive_hint: boolean | null;
};

export type McpServerView = {
  name: string;
  transport: McpTransportKind;
  enabled: boolean;
  timeout_s: number;
  url: string | null;
  command: string | null;
  args: string[];
  header_keys: string[];
  env_keys: string[];
  has_headers: boolean;
  has_env: boolean;
  status: McpServerStatus;
  error_message: string | null;
  last_checked_at: string | null;
  tools: McpToolInfo[];
};

export type McpSummary = {
  total: number;
  connected: number;
  error: number;
  disabled: number;
  tool_count: number;
};

export type McpServersOverview = {
  servers: McpServerView[];
  summary: McpSummary;
};

export type McpHttpUpsertPayload = {
  transport: "http";
  url: string;
  headers?: Record<string, string | null>;
  clear_headers?: boolean;
  enabled?: boolean;
  timeout_s?: number;
};

export type McpStdioUpsertPayload = {
  transport: "stdio";
  command: string;
  args?: string[];
  env?: Record<string, string | null>;
  clear_env?: boolean;
  enabled?: boolean;
  timeout_s?: number;
};

export type McpServerUpsertPayload =
  | McpHttpUpsertPayload
  | McpStdioUpsertPayload;

export type McpTestResult = {
  ok: boolean;
  status: "connected" | "error";
  tools: McpToolInfo[];
  error_message: string | null;
  latency_ms: number;
};

export type ExtensionSkillSource =
  | "user_skill"
  | "user_plugin"
  | "plugin"
  | "builtin";

export type ExtensionSkillStatus = "ready" | "invalid";

export type ExtensionSkillView = {
  name: string;
  description: string;
  path: string;
  source: ExtensionSkillSource;
  status: ExtensionSkillStatus;
  error: string | null;
};

export type ExtensionSkillsOverview = {
  user_skills_dir: string;
  skills: ExtensionSkillView[];
};
