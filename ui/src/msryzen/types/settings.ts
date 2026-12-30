export type PluginInstalledVia =
  | "user_location"
  | "config_location"
  | "managed"
  | "path"
  | "missing";

export type ToolInstallPhase =
  | "downloading"
  | "verifying"
  | "extracting"
  | "done"
  | "error";

export type ToolInstallProgress = {
  phase: ToolInstallPhase;
  downloaded_bytes: number;
  total_bytes: number | null;
  percent: number | null;
  message?: string;
  error_code?: string | null;
};

export type PluginVersionStatus = "match" | "mismatch" | "unknown";

export type PluginProbeStatus = {
  plugin_id: string;
  version: string;
  status: "ready" | "missing";
  installed_via: PluginInstalledVia;
  location?: string | null;
  source_type?: string;
  detail?: string | null;
  is_user_plugin?: boolean;
  download_url?: string | null;
  installable?: boolean;
  detected_version?: string | null;
  version_status?: PluginVersionStatus;
};

export type SettingsView = {
  model: string;
  base_url: string | null;
  has_api_key: boolean;
  api_key_masked?: string | null;
  max_input_tokens: number | null;
  tool_locations: Record<string, string>;
  tools: PluginProbeStatus[];
};

export type SettingsUpdatePayload = {
  model?: string;
  base_url?: string | null;
  api_key?: string | null;
  max_input_tokens?: number | null;
  tool_locations?: Record<string, string>;
};

export type WorkspaceTreeNode = {
  name: string;
  path: string;
  is_dir: boolean;
  size?: number | null;
  preview?: string | null;
  children?: WorkspaceTreeNode[];
};
