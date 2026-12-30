import type {
  ExtensionSkillSource,
  ExtensionSkillsOverview,
  ExtensionSkillView,
  McpServerStatus,
  McpServersOverview,
  McpServerView,
  McpSummary,
  McpTestResult,
  McpToolInfo,
  McpTransportKind,
} from "@/msryzen/types";
import { isRecord, readString } from "@/msryzen/api/parsers";

const SKILL_SOURCES = new Set<string>([
  "user_skill",
  "user_plugin",
  "plugin",
  "builtin",
]);

const readNullableString = (value: unknown): string | null =>
  typeof value === "string" && value.length > 0 ? value : null;

const readNullableBoolean = (value: unknown): boolean | null =>
  typeof value === "boolean" ? value : null;

const readStringArray = (value: unknown): string[] => {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
};

const readNumber = (value: unknown, fallback = 0): number =>
  typeof value === "number" && Number.isFinite(value) ? value : fallback;

const parseTransport = (value: unknown): McpTransportKind =>
  value === "stdio" ? "stdio" : "http";

const parseServerStatus = (value: unknown): McpServerStatus => {
  if (value === "connected" || value === "error" || value === "disabled") {
    return value;
  }
  return "disabled";
};

export const parseMcpToolInfo = (raw: unknown): McpToolInfo | null => {
  if (!isRecord(raw)) return null;
  const name = readString(raw.name);
  if (!name) return null;
  return {
    name,
    namespaced_name: readString(raw.namespaced_name, name),
    description: readString(raw.description),
    read_only_hint: readNullableBoolean(raw.read_only_hint),
    destructive_hint: readNullableBoolean(raw.destructive_hint),
  };
};

const parseMcpToolList = (raw: unknown): McpToolInfo[] => {
  if (!Array.isArray(raw)) return [];
  const items: McpToolInfo[] = [];
  for (const entry of raw) {
    const parsed = parseMcpToolInfo(entry);
    if (parsed) items.push(parsed);
  }
  return items;
};

export const parseMcpServerView = (raw: unknown): McpServerView => {
  if (!isRecord(raw)) {
    throw new Error("Invalid MCP server payload");
  }
  const name = readString(raw.name);
  if (!name) {
    throw new Error("Missing MCP server name");
  }
  return {
    name,
    transport: parseTransport(raw.transport),
    enabled: Boolean(raw.enabled),
    timeout_s: readNumber(raw.timeout_s, 15),
    url: readNullableString(raw.url),
    command: readNullableString(raw.command),
    args: readStringArray(raw.args),
    header_keys: readStringArray(raw.header_keys),
    env_keys: readStringArray(raw.env_keys),
    has_headers: Boolean(raw.has_headers),
    has_env: Boolean(raw.has_env),
    status: parseServerStatus(raw.status),
    error_message: readNullableString(raw.error_message),
    last_checked_at: readNullableString(raw.last_checked_at),
    tools: parseMcpToolList(raw.tools),
  };
};

const computeSummary = (servers: McpServerView[]): McpSummary => {
  let connected = 0;
  let error = 0;
  let disabled = 0;
  let toolCount = 0;
  for (const server of servers) {
    if (server.status === "connected") {
      connected += 1;
      toolCount += server.tools.length;
    } else if (server.status === "error") {
      error += 1;
    } else {
      disabled += 1;
    }
  }
  return {
    total: servers.length,
    connected,
    error,
    disabled,
    tool_count: toolCount,
  };
};

const parseMcpSummary = (
  raw: unknown,
  servers: McpServerView[]
): McpSummary => {
  if (!isRecord(raw)) return computeSummary(servers);
  return {
    total: readNumber(raw.total, servers.length),
    connected: readNumber(raw.connected),
    error: readNumber(raw.error),
    disabled: readNumber(raw.disabled),
    tool_count: readNumber(raw.tool_count),
  };
};

export const parseMcpServersOverview = (raw: unknown): McpServersOverview => {
  if (!isRecord(raw)) {
    throw new Error("Invalid MCP overview payload");
  }
  const list = Array.isArray(raw.servers) ? raw.servers : [];
  const servers: McpServerView[] = [];
  for (const item of list) {
    if (isRecord(item) && readString(item.name)) {
      servers.push(parseMcpServerView(item));
    }
  }
  return {
    servers,
    summary: parseMcpSummary(raw.summary, servers),
  };
};

export const parseMcpTestResult = (raw: unknown): McpTestResult => {
  if (!isRecord(raw)) {
    throw new Error("Invalid MCP test result payload");
  }
  const ok = Boolean(raw.ok);
  const status = raw.status === "connected" ? "connected" : "error";
  return {
    ok,
    status,
    tools: parseMcpToolList(raw.tools),
    error_message: readNullableString(raw.error_message),
    latency_ms: readNumber(raw.latency_ms),
  };
};

const parseSkillSource = (value: unknown): ExtensionSkillSource => {
  if (typeof value === "string" && SKILL_SOURCES.has(value)) {
    return value as ExtensionSkillSource;
  }
  return "builtin";
};

export const parseExtensionSkillView = (
  raw: unknown
): ExtensionSkillView | null => {
  if (!isRecord(raw)) return null;
  const name = readString(raw.name);
  const path = readString(raw.path);
  if (!name || !path) return null;
  return {
    name,
    description: readString(raw.description),
    path,
    source: parseSkillSource(raw.source),
    status: raw.status === "invalid" ? "invalid" : "ready",
    error: readNullableString(raw.error),
  };
};

export const parseExtensionSkillsOverview = (
  raw: unknown
): ExtensionSkillsOverview => {
  if (!isRecord(raw)) {
    throw new Error("Invalid extension skills payload");
  }
  const list = Array.isArray(raw.skills) ? raw.skills : [];
  const skills: ExtensionSkillView[] = [];
  for (const item of list) {
    const parsed = parseExtensionSkillView(item);
    if (parsed) skills.push(parsed);
  }
  return {
    user_skills_dir: readString(raw.user_skills_dir),
    skills,
  };
};
