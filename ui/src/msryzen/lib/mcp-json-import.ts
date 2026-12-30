import type {
  McpHttpUpsertPayload,
  McpServerUpsertPayload,
  McpStdioUpsertPayload,
  McpTransportKind,
} from "@/msryzen/types";

export const MCP_SERVER_NAME_RE = /^[a-z0-9][a-z0-9_-]{0,47}$/;
export const USER_SKILL_DIR_NAME_RE = /^[a-z0-9][a-z0-9-]{0,63}$/;
export const MCP_DEFAULT_TIMEOUT_S = 15;
export const MCP_MIN_TIMEOUT_S = 1;
export const MCP_MAX_TIMEOUT_S = 300;

export type SecretRowDraft = {
  id: string;
  key: string;
  value: string;
  isSaved: boolean;
};

export type McpImportEntry = {
  name: string;
  payload: McpServerUpsertPayload;
};

export type McpImportErrorCode =
  | "empty_input"
  | "invalid_json"
  | "expected_object"
  | "no_servers"
  | "invalid_server_name"
  | "invalid_server_config"
  | "invalid_transport"
  | "missing_url"
  | "missing_command"
  | "invalid_args"
  | "invalid_string_map"
  | "invalid_timeout"
  | "invalid_enabled"
  | "duplicate_server_names";

export type McpImportParseResult =
  | { ok: true; entries: McpImportEntry[] }
  | {
      ok: false;
      code: McpImportErrorCode;
      serverName?: string;
      duplicateNames?: string[];
    };

const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

// Disallow "__" because it delimits MCP server and tool names in namespaced tool IDs.
export const validateMcpServerName = (name: string): boolean =>
  MCP_SERVER_NAME_RE.test(name) && !name.includes("__");

export const isValidHttpUrl = (raw: string): boolean => {
  const trimmed = raw.trim();
  if (!trimmed || /\s/.test(trimmed)) return false;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return false;
    }
    return !parsed.username && !parsed.password && parsed.hostname.length > 0;
  } catch {
    return false;
  }
};

export const parseMcpTimeout = (raw: string): number | null => {
  const trimmed = raw.trim();
  if (!trimmed) return MCP_DEFAULT_TIMEOUT_S;
  const parsed = Number(trimmed);
  if (
    !Number.isFinite(parsed) ||
    parsed < MCP_MIN_TIMEOUT_S ||
    parsed > MCP_MAX_TIMEOUT_S
  ) {
    return null;
  }
  return parsed;
};

export const parseStdioArgsLines = (raw: string): string[] =>
  raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);

// Preserves untouched saved secrets while emitting null deletions for removed keys.
export const buildSecretPatch = (
  rows: readonly SecretRowDraft[],
  originalKeys: readonly string[]
): Record<string, string | null> | undefined => {
  const originalSet = new Set(originalKeys);
  const keptKeys = new Set<string>();
  const patch: Record<string, string | null> = {};

  for (const row of rows) {
    const key = row.key.trim();
    if (!key) continue;
    keptKeys.add(key);
    if (row.isSaved && row.value === "" && originalSet.has(key)) {
      continue;
    }
    patch[key] = row.value;
  }

  for (const origKey of originalKeys) {
    if (!keptKeys.has(origKey)) {
      patch[origKey] = null;
    }
  }

  return Object.keys(patch).length > 0 ? patch : undefined;
};

const normalizeTransport = (
  entry: Record<string, unknown>
): McpTransportKind | null => {
  const raw = entry.transport ?? entry.type;
  if (typeof raw === "string") {
    const lower = raw.trim().toLowerCase();
    if (
      lower === "http" ||
      lower === "streamable-http" ||
      lower === "streamablehttp"
    ) {
      return "http";
    }
    if (lower === "stdio") return "stdio";
    return null;
  }
  if (raw !== undefined) return null;
  const hasUrl = typeof entry.url === "string" && entry.url.trim().length > 0;
  const hasCmd =
    typeof entry.command === "string" && entry.command.trim().length > 0;
  if (hasUrl && !hasCmd) return "http";
  if (hasCmd && !hasUrl) return "stdio";
  return null;
};

const parseStringMap = (
  raw: unknown
): { ok: true; map: Record<string, string> } | { ok: false } => {
  if (raw === undefined) return { ok: true, map: {} };
  if (!isPlainObject(raw)) return { ok: false };
  const map: Record<string, string> = {};
  for (const [key, val] of Object.entries(raw)) {
    const cleanedKey = key.trim();
    if (!cleanedKey || typeof val !== "string") return { ok: false };
    map[cleanedKey] = val;
  }
  return { ok: true, map };
};

type CommonEntryOptions = {
  enabled: boolean;
  timeoutS: number;
};

const parseCommonOptions = (
  raw: Record<string, unknown>
):
  | { ok: true; value: CommonEntryOptions }
  | { ok: false; code: McpImportErrorCode } => {
  const enabled = raw.enabled === undefined ? true : raw.enabled;
  if (typeof enabled !== "boolean") {
    return { ok: false, code: "invalid_enabled" };
  }
  if (raw.timeout_s === undefined) {
    return { ok: true, value: { enabled, timeoutS: MCP_DEFAULT_TIMEOUT_S } };
  }
  if (typeof raw.timeout_s !== "number") {
    return { ok: false, code: "invalid_timeout" };
  }
  const timeoutS = parseMcpTimeout(String(raw.timeout_s));
  if (timeoutS === null) {
    return { ok: false, code: "invalid_timeout" };
  }
  return { ok: true, value: { enabled, timeoutS } };
};

const parseHttpEntry = (
  name: string,
  raw: Record<string, unknown>,
  common: CommonEntryOptions
):
  | { ok: true; entry: McpImportEntry }
  | { ok: false; code: McpImportErrorCode } => {
  const url = typeof raw.url === "string" ? raw.url.trim() : "";
  if (!isValidHttpUrl(url)) return { ok: false, code: "missing_url" };
  const headersResult = parseStringMap(raw.headers);
  if (!headersResult.ok) return { ok: false, code: "invalid_string_map" };
  const payload: McpHttpUpsertPayload = {
    transport: "http",
    url,
    clear_headers: true,
    enabled: common.enabled,
    timeout_s: common.timeoutS,
  };
  if (Object.keys(headersResult.map).length > 0) {
    payload.headers = headersResult.map;
  }
  return { ok: true, entry: { name, payload } };
};

const parseStdioEntry = (
  name: string,
  raw: Record<string, unknown>,
  common: CommonEntryOptions
):
  | { ok: true; entry: McpImportEntry }
  | { ok: false; code: McpImportErrorCode } => {
  const command = typeof raw.command === "string" ? raw.command.trim() : "";
  if (!command) return { ok: false, code: "missing_command" };
  let args: string[] = [];
  if (raw.args !== undefined) {
    const validArgs =
      Array.isArray(raw.args) &&
      raw.args.every((item) => typeof item === "string");
    if (!validArgs) return { ok: false, code: "invalid_args" };
    args = raw.args as string[];
  }
  const envResult = parseStringMap(raw.env);
  if (!envResult.ok) return { ok: false, code: "invalid_string_map" };
  const payload: McpStdioUpsertPayload = {
    transport: "stdio",
    command,
    args,
    clear_env: true,
    enabled: common.enabled,
    timeout_s: common.timeoutS,
  };
  if (Object.keys(envResult.map).length > 0) {
    payload.env = envResult.map;
  }
  return { ok: true, entry: { name, payload } };
};

const parseSingleEntry = (
  name: string,
  raw: unknown
):
  | { ok: true; entry: McpImportEntry }
  | { ok: false; code: McpImportErrorCode } => {
  if (!validateMcpServerName(name)) {
    return { ok: false, code: "invalid_server_name" };
  }
  if (!isPlainObject(raw)) {
    return { ok: false, code: "invalid_server_config" };
  }
  const transport = normalizeTransport(raw);
  if (!transport) return { ok: false, code: "invalid_transport" };
  const common = parseCommonOptions(raw);
  if (!common.ok) return common;
  return transport === "http"
    ? parseHttpEntry(name, raw, common.value)
    : parseStdioEntry(name, raw, common.value);
};

export const parseMcpImportJson = (
  rawText: string,
  existingNames?: ReadonlySet<string>
): McpImportParseResult => {
  const trimmed = rawText.trim();
  if (!trimmed) return { ok: false, code: "empty_input" };

  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    return { ok: false, code: "invalid_json" };
  }
  if (!isPlainObject(parsed)) {
    return { ok: false, code: "expected_object" };
  }

  const serverMap = "mcpServers" in parsed ? parsed.mcpServers : parsed;
  if (!isPlainObject(serverMap)) {
    return { ok: false, code: "expected_object" };
  }

  const pairs = Object.entries(serverMap);
  if (pairs.length === 0) {
    return { ok: false, code: "no_servers" };
  }

  const entries: McpImportEntry[] = [];
  for (const [name, config] of pairs) {
    const result = parseSingleEntry(name, config);
    if (!result.ok) {
      return { ok: false, code: result.code, serverName: name };
    }
    entries.push(result.entry);
  }
  if (existingNames && existingNames.size > 0) {
    const collisions = entries
      .map((entry) => entry.name)
      .filter((name) => existingNames.has(name));
    if (collisions.length > 0) {
      return {
        ok: false,
        code: "duplicate_server_names",
        serverName: collisions.join(", "),
        duplicateNames: collisions,
      };
    }
  }
  return { ok: true, entries };
};

// Backend DELETE /extensions/skills/{name} resolves the directory segment under user_skills/.
export const extractUserSkillDirName = (path: string): string | null => {
  const match = path.match(/^\/user_skills\/([^/]+)\//);
  return match?.[1] ?? null;
};

export const isDeletableUserSkillDirName = (
  dirName: string | null
): dirName is string =>
  dirName !== null && USER_SKILL_DIR_NAME_RE.test(dirName);
