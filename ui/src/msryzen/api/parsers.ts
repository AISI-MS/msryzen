import { isSafeHttpUrl } from "@/msryzen/lib/web-preview";
import type {
  PluginInstalledVia,
  PluginProbeStatus,
  PluginVersionStatus,
  SettingsView,
  WorkspaceTreeNode,
} from "@/msryzen/types";

const INSTALLED_VIA_VALUES = new Set<string>([
  "user_location",
  "config_location",
  "managed",
  "path",
  "missing",
]);

export const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

export const readString = (value: unknown, fallback = ""): string =>
  typeof value === "string" ? value : fallback;

const readNullableString = (value: unknown): string | null =>
  typeof value === "string" && value.length > 0 ? value : null;

const readNullableNumber = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;

const parseInstalledVia = (value: unknown): PluginInstalledVia => {
  if (typeof value === "string" && INSTALLED_VIA_VALUES.has(value)) {
    return value as PluginInstalledVia;
  }
  return "missing";
};

const parseToolLocations = (raw: unknown): Record<string, string> => {
  if (!isRecord(raw)) return {};
  const result: Record<string, string> = {};
  for (const [key, value] of Object.entries(raw)) {
    if (typeof value === "string") {
      result[key] = value;
    }
  }
  return result;
};

const VERSION_STATUS_VALUES = new Set<string>([
  "match",
  "mismatch",
  "unknown",
]);

const parseVersionStatus = (value: unknown): PluginVersionStatus => {
  if (typeof value === "string" && VERSION_STATUS_VALUES.has(value)) {
    return value as PluginVersionStatus;
  }
  return "unknown";
};

const parseSinglePluginProbe = (item: unknown): PluginProbeStatus | null => {
  if (!isRecord(item)) return null;
  const pluginId = readString(item.plugin_id ?? item.id ?? item.name);
  if (!pluginId) return null;
  const rawStatus = readString(item.status, "missing");
  const status = rawStatus === "ready" ? "ready" : "missing";
  const rawDownloadUrl = readNullableString(item.download_url);
  return {
    plugin_id: pluginId,
    version: readString(item.version),
    status,
    installed_via: parseInstalledVia(item.installed_via),
    location: readNullableString(item.location ?? item.path),
    source_type: readString(item.source_type, "manual"),
    detail: readNullableString(item.detail),
    is_user_plugin: Boolean(item.is_user_plugin),
    download_url:
      rawDownloadUrl && isSafeHttpUrl(rawDownloadUrl) ? rawDownloadUrl : null,
    installable: Boolean(item.installable),
    detected_version: readNullableString(item.detected_version),
    version_status: parseVersionStatus(item.version_status),
  };
};

export const parsePluginProbeList = (raw: unknown): PluginProbeStatus[] => {
  let list: unknown = raw;
  if (isRecord(raw)) {
    list = raw.tools ?? raw.plugins ?? raw.items ?? [];
  }
  if (!Array.isArray(list)) return [];
  const items: PluginProbeStatus[] = [];
  for (const entry of list) {
    const parsed = parseSinglePluginProbe(entry);
    if (parsed) items.push(parsed);
  }
  return items;
};

export const parseSettingsView = (raw: unknown): SettingsView => {
  if (!isRecord(raw)) {
    throw new Error("Invalid settings payload");
  }
  const modelValue = readString(raw.model ?? raw.model_spec);
  const rawLocations = raw.tool_locations ?? raw.user_locations;
  const rawTools = raw.tools ?? raw.plugins;
  return {
    model: modelValue,
    base_url: readNullableString(raw.base_url),
    has_api_key: Boolean(raw.has_api_key),
    api_key_masked: readNullableString(raw.api_key_masked),
    max_input_tokens: readNullableNumber(raw.max_input_tokens),
    tool_locations: parseToolLocations(rawLocations),
    tools: parsePluginProbeList(rawTools),
  };
};

const isDirFlag = (item: Record<string, unknown>): boolean => {
  if (typeof item.is_dir === "boolean") return item.is_dir;
  const kind = readString(item.type ?? item.kind);
  return kind === "dir" || kind === "directory";
};

const parseTreeNode = (item: unknown): WorkspaceTreeNode | null => {
  if (!isRecord(item)) return null;
  const name = readString(item.name);
  const path = readString(item.path);
  if (!name || !path) return null;
  const children = Array.isArray(item.children)
    ? parseWorkspaceTree(item.children)
    : undefined;
  return {
    name,
    path,
    is_dir: isDirFlag(item),
    size: readNullableNumber(item.size ?? item.bytes),
    preview: readNullableString(item.preview),
    children,
  };
};

export const parseWorkspaceTree = (raw: unknown): WorkspaceTreeNode[] => {
  let list: unknown = raw;
  if (isRecord(raw)) {
    list = raw.entries ?? raw.nodes ?? raw.items ?? raw.children ?? [];
  }
  if (!Array.isArray(list)) return [];
  const nodes: WorkspaceTreeNode[] = [];
  for (const item of list) {
    const parsed = parseTreeNode(item);
    if (parsed) nodes.push(parsed);
  }
  return nodes;
};
