export type ToolDisplayLocale = "zh" | "en";

type LocalizedPair = {
  zh: string;
  en: string;
};

const HIDDEN_TOOL_NAMES = new Set<string>(["write_todos"]);
const MCP_TOOL_NAME_RE = /^mcp_([a-z0-9][a-z0-9_-]*?)__(.+)$/i;

export type ParsedMcpToolName = {
  server: string;
  tool: string;
};

export const parseMcpToolName = (name: string): ParsedMcpToolName | null => {
  const match = name.trim().match(MCP_TOOL_NAME_RE);
  if (!match) return null;
  return { server: match[1], tool: match[2] };
};

const TOOL_VERB_MAP: Record<string, LocalizedPair> = {
  read_file: { zh: "读取文件", en: "Read file" },
  write_file: { zh: "写入文件", en: "Write file" },
  edit_file: { zh: "编辑文件", en: "Edit file" },
  ls: { zh: "列出目录", en: "List directory" },
  glob: { zh: "查找文件", en: "Find files" },
  grep: { zh: "搜索内容", en: "Search content" },
  execute: { zh: "执行命令", en: "Run command" },
  run_background_command: { zh: "后台执行命令", en: "Run background command" },
  run_tool: { zh: "运行分析工具", en: "Run analysis tool" },
  check_run: { zh: "查询运行状态", en: "Check run status" },
  cancel_run: { zh: "取消后台任务", en: "Cancel background run" },
  task: { zh: "委派子代理", en: "Delegate sub-agent" },
  install_user_plugin: { zh: "注册自定义工具", en: "Register custom plugin" },
  list_tools: { zh: "查看可用工具", en: "List available tools" },
  describe_tool: { zh: "查看工具说明", en: "Inspect tool spec" },
  search_tools: { zh: "搜索工具", en: "Search tools" },
  web_search: { zh: "网页搜索", en: "Search web" },
  fetch_url: { zh: "获取网页", en: "Fetch URL" },
  study_init: { zh: "初始化参数调优", en: "Initialize optimization" },
  study_record: { zh: "记录试验结果", en: "Record trial" },
  study_suggest: { zh: "生成下一组候选参数", en: "Suggest next candidates" },
  study_conclude: { zh: "总结调优结论", en: "Conclude optimization" },
  propose_user_skill: { zh: "提议新增技能", en: "Propose custom skill" },
};

export const BUILTIN_TOOL_NAMES: readonly string[] = Object.keys(TOOL_VERB_MAP);

export const shouldHideToolCall = (name: string): boolean =>
  HIDDEN_TOOL_NAMES.has(name);

const humanizeCustomToolName = (raw: string): string => {
  const cleaned = raw.trim();
  if (!cleaned) return "";
  return cleaned
    .replace(/[_-]+/g, " ")
    .replace(/\s+/g, " ")
    .split(" ")
    .filter(Boolean)
    .map((word) => word[0].toUpperCase() + word.slice(1))
    .join(" ");
};

export const getToolVerb = (
  name: string,
  locale: ToolDisplayLocale
): string => {
  const entry = TOOL_VERB_MAP[name];
  if (entry) return entry[locale];
  const mcp = parseMcpToolName(name);
  if (mcp) {
    const label = humanizeCustomToolName(mcp.tool) || mcp.tool;
    return `[${mcp.server}] ${label}`;
  }
  const humanized = humanizeCustomToolName(name);
  if (humanized) return humanized;
  return locale === "zh" ? "执行操作" : "Run operation";
};

const readStringField = (
  args: Record<string, unknown>,
  keys: readonly string[]
): string => {
  for (const key of keys) {
    const val = args[key];
    if (typeof val === "string" && val.trim().length > 0) {
      return val.trim();
    }
  }
  return "";
};

export const shortPathLabel = (pathStr: string, maxLen = 56): string => {
  const trimmed = pathStr.trim();
  if (!trimmed || trimmed === "/" || trimmed === ".") return trimmed;
  const stripped = trimmed.replace(/[\\/]+$/, "");
  if (!stripped) return "/";
  const parts = stripped
    .split(/[\\/]/)
    .filter((seg) => seg.length > 0 && seg !== ".");
  if (parts.length === 0) return trimmed;
  const file = parts[parts.length - 1];
  if (parts.length === 1) return truncateInline(file, maxLen);
  const parent = parts[parts.length - 2];
  const combined = `${parent}/${file}`;
  if (combined.length <= maxLen) return combined;
  if (file.length >= maxLen - 2) return truncateInline(file, maxLen);
  const availParent = maxLen - file.length - 2;
  return `…${parent.slice(-availParent)}/${file}`;
};

const truncateInline = (text: string, maxLen = 76): string => {
  const firstLine = text.split(/\r?\n/, 1)[0]?.trim() ?? "";
  if (firstLine.length <= maxLen) return firstLine;
  return `${firstLine.slice(0, maxLen - 1)}…`;
};

const summarizeRunToolArgs = (args: Record<string, unknown>): string => {
  const tool = readStringField(args, ["tool", "tool_id", "name"]);
  const inputs = args.inputs;
  if (Array.isArray(inputs) && inputs.length > 1) {
    return tool ? `${tool} (${inputs.length})` : `${inputs.length}`;
  }
  const inputFile = readStringField(args, ["input", "file_path", "path"]);
  if (tool && inputFile) return `${tool} · ${shortPathLabel(inputFile)}`;
  return tool;
};

const summarizeSearchArgs = (args: Record<string, unknown>): string => {
  const pattern = readStringField(args, ["pattern", "query"]);
  const path = readStringField(args, ["path", "glob"]);
  if (pattern && path) {
    return truncateInline(`${pattern} (${shortPathLabel(path, 36)})`);
  }
  return truncateInline(pattern || path);
};

const summarizeDirArg = (args: Record<string, unknown>): string => {
  const dir = readStringField(args, ["path", "dir", "directory"]);
  if (!dir) return ".";
  if (dir === "/" || dir === ".") return dir;
  return shortPathLabel(dir);
};

const summarizeFileArg = (args: Record<string, unknown>): string => {
  const path = readStringField(args, ["file_path", "path", "target_file"]);
  if (!path) return "";
  return shortPathLabel(path);
};

export const getToolFullTooltip = (
  name: string,
  args: Record<string, unknown>
): string | undefined => {
  const full = readStringField(args, [
    "file_path",
    "target_file",
    "path",
    "dir",
    "directory",
    "command",
    "commands",
    "cmd",
    "url",
    "uri",
    "query",
    "pattern",
  ]);
  return full || (name ? undefined : undefined);
};

const SUMMARY_FORMATTERS: Record<
  string,
  (args: Record<string, unknown>, locale: ToolDisplayLocale) => string
> = {
  read_file: summarizeFileArg,
  write_file: summarizeFileArg,
  edit_file: summarizeFileArg,
  ls: summarizeDirArg,
  glob: summarizeSearchArgs,
  grep: summarizeSearchArgs,
  execute: (args) =>
    truncateInline(readStringField(args, ["command", "commands", "cmd"]), 80),
  run_background_command: (args) =>
    truncateInline(readStringField(args, ["command", "commands", "cmd"]), 80),
  run_tool: summarizeRunToolArgs,
  check_run: (args) => readStringField(args, ["run_id", "batch_id", "job_id"]),
  cancel_run: (args) => readStringField(args, ["run_id", "batch_id", "job_id"]),
  install_user_plugin: (args) =>
    readStringField(args, ["plugin_id", "tool_id"]),
  describe_tool: (args) => readStringField(args, ["tool", "tool_id", "name"]),
  search_tools: (args) =>
    truncateInline(readStringField(args, ["query", "q", "pattern"])),
  web_search: (args) =>
    truncateInline(readStringField(args, ["query", "q", "pattern"])),
  fetch_url: (args) => truncateInline(readStringField(args, ["url", "uri"])),
  task: (args) =>
    truncateInline(
      readStringField(args, ["description", "subagent_type", "prompt"]),
      72
    ),
  study_init: (args) => truncateInline(readStringField(args, ["goal"]), 72),
  study_record: (args) =>
    truncateInline(
      readStringField(args, ["change_summary", "hypothesis"]),
      72
    ),
  study_conclude: (args) =>
    truncateInline(readStringField(args, ["summary", "note"]), 72),
  study_suggest: (args) =>
    truncateInline(readStringField(args, ["tool", "metric"]), 64),
  propose_user_skill: (args) =>
    truncateInline(readStringField(args, ["name", "skill_name", "title"]), 64),
};

const MCP_PATH_ARG_KEYS = ["source_path", "file_path", "path"] as const;
const MCP_LABEL_ARG_KEYS = [
  "slug",
  "query",
  "q",
  "url",
  "uri",
  "name",
  "id",
] as const;

const summarizeMcpArgs = (args: Record<string, unknown>): string => {
  const pathVal = readStringField(args, MCP_PATH_ARG_KEYS);
  if (pathVal) return shortPathLabel(pathVal, 64);
  const labelVal = readStringField(args, MCP_LABEL_ARG_KEYS);
  if (labelVal) return truncateInline(labelVal, 64);
  for (const val of Object.values(args)) {
    if (typeof val === "string" && val.trim().length > 0) {
      return truncateInline(val, 64);
    }
  }
  return "";
};

export const formatToolSummary = (
  name: string,
  args: Record<string, unknown>,
  locale: ToolDisplayLocale
): string => {
  const formatter = SUMMARY_FORMATTERS[name];
  if (formatter) return formatter(args, locale);
  if (parseMcpToolName(name)) return summarizeMcpArgs(args);
  for (const val of Object.values(args)) {
    if (typeof val === "string" && val.trim().length > 0) {
      return truncateInline(val, 64);
    }
  }
  return "";
};

export const formatElapsedDuration = (seconds: number): string => {
  if (!Number.isFinite(seconds) || seconds < 0) return "0s";
  if (seconds < 60) {
    const rounded =
      Number.isInteger(seconds) || seconds >= 10
        ? Math.round(seconds)
        : Math.round(seconds * 10) / 10;
    return `${rounded}s`;
  }
  const total = Math.floor(seconds);
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}m ${secs}s`;
};

const SHELL_FAIL_RE =
  /\[Command (?:failed with exit code -?\d+|terminated after exceeding [^\]]+)\]/;

export const isToolResultError = (result: string | undefined): boolean => {
  if (!result || typeof result !== "string") return false;
  if (SHELL_FAIL_RE.test(result)) return true;
  const trimmed = result.trim();
  if (!trimmed.startsWith("{")) return false;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return false;
    }
    const rec = parsed as Record<string, unknown>;
    if (rec.ok === false) return true;
    if (rec.status === "error") return true;
    return false;
  } catch {
    return false;
  }
};

export type ParsedWakeNotification = {
  kind: "tool_run" | "tool_batch";
  runId: string | null;
  tool: string | null;
  status: string;
  durationS: number | null;
  completedCount: number | null;
  totalCount: number | null;
  failedCount: number | null;
};

const SINGLE_WAKE_RE =
  /Background run `([^`]+)` \(([^)]+)\) finished with status `([^`]+)`(?: in ([0-9.]+)s)?/i;
const BATCH_WAKE_RE =
  /Background batch `([^`]+)` \(([^)]+)\) finished with status `([^`]+)`(?::\s*(\d+)\/(\d+)\s*completed)?/i;

const readOptStr = (
  data: Record<string, unknown> | undefined,
  keys: readonly string[]
): string | null => {
  if (!data) return null;
  for (const key of keys) {
    const val = data[key];
    if (typeof val === "string" && val.trim().length > 0) {
      return val.trim();
    }
  }
  return null;
};

const readOptNum = (
  data: Record<string, unknown> | undefined,
  keys: readonly string[]
): number | null => {
  if (!data) return null;
  for (const key of keys) {
    const val = data[key];
    if (typeof val === "number" && Number.isFinite(val)) return val;
  }
  return null;
};

const parseOptionalFloat = (raw: string | undefined): number | null => {
  if (!raw) return null;
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? parsed : null;
};

type ContentWakeFields = {
  isBatch: boolean;
  runId: string | null;
  tool: string | null;
  status: string | null;
  durationS: number | null;
  completedCount: number | null;
  totalCount: number | null;
};

const extractWakeFromContent = (content: string): ContentWakeFields => {
  const batchMatch = content.match(BATCH_WAKE_RE);
  if (batchMatch) {
    return {
      isBatch: true,
      runId: batchMatch[1] ?? null,
      tool: batchMatch[2] ?? null,
      status: batchMatch[3] ?? null,
      durationS: null,
      completedCount: parseOptionalFloat(batchMatch[4]),
      totalCount: parseOptionalFloat(batchMatch[5]),
    };
  }
  const singleMatch = content.match(SINGLE_WAKE_RE);
  if (singleMatch) {
    return {
      isBatch: false,
      runId: singleMatch[1] ?? null,
      tool: singleMatch[2] ?? null,
      status: singleMatch[3] ?? null,
      durationS: parseOptionalFloat(singleMatch[4]),
      completedCount: null,
      totalCount: null,
    };
  }
  return {
    isBatch: false,
    runId: null,
    tool: null,
    status: null,
    durationS: null,
    completedCount: null,
    totalCount: null,
  };
};

export type LiveRunUpdate = {
  status: string;
  durationS: number | null;
  completedCount?: number | null;
  totalCount?: number | null;
  failedCount?: number | null;
};

const ACTIVE_LIVE_RUN_STATUSES = new Set(["pending", "queued", "running"]);

export const EMPTY_LIVE_RUN_UPDATES: ReadonlyMap<string, LiveRunUpdate> =
  new Map();

export const isActiveLiveRunStatus = (status: string): boolean =>
  ACTIVE_LIVE_RUN_STATUSES.has(status);

export const mergeLiveRunUpdate = (
  updates: Map<string, LiveRunUpdate>,
  runId: string,
  incoming: LiveRunUpdate
): void => {
  const prev = updates.get(runId);
  if (!prev) {
    updates.set(runId, incoming);
    return;
  }
  const prevTerminal = !isActiveLiveRunStatus(prev.status);
  const incomingActive = isActiveLiveRunStatus(incoming.status);
  const nextStatus =
    prevTerminal && incomingActive
      ? prev.status
      : incoming.status || prev.status;
  updates.set(runId, {
    status: nextStatus,
    durationS: incoming.durationS ?? prev.durationS,
    completedCount: incoming.completedCount ?? prev.completedCount ?? null,
    totalCount: incoming.totalCount ?? prev.totalCount ?? null,
    failedCount: incoming.failedCount ?? prev.failedCount ?? null,
  });
};

export const areLiveRunUpdatesEqual = (
  a: ReadonlyMap<string, LiveRunUpdate>,
  b: ReadonlyMap<string, LiveRunUpdate>
): boolean => {
  if (a.size !== b.size) return false;
  for (const [runId, next] of b.entries()) {
    const prev = a.get(runId);
    if (!prev) return false;
    if (
      prev.status !== next.status ||
      prev.durationS !== next.durationS ||
      prev.completedCount !== next.completedCount ||
      prev.totalCount !== next.totalCount ||
      prev.failedCount !== next.failedCount
    ) {
      return false;
    }
  }
  return true;
};

export {
  type ArgParseErrorCode,
  type ParseArgResult,
  type ValidateArgsResult,
  initArgDrafts,
  parseEditedArgDraft,
  serializeArgDraft,
  validateAndParseArgs,
} from "@/msryzen/lib/tool-arg-drafts";

const RUN_ID_TIMESTAMP_RE = /^\d{8}-\d{6}-/;
const NUMERIC_SUFFIX_RE = /^\d+$/;

// Extracts a concise human-meaningful suffix from protocol v1 run IDs
// (`YYYYMMDD-HHMMSS-<tool>[-batch][-<label>]`) to distinguish adjacent runs.
export const extractRunShortLabel = (
  runId: string | null | undefined,
  tool: string | null | undefined
): string | null => {
  if (!runId) return null;
  let rest = runId.trim().replace(RUN_ID_TIMESTAMP_RE, "");
  if (!rest || rest === runId.trim()) return null;
  const cleanTool = tool?.trim().toLowerCase();
  if (cleanTool) {
    const batchPrefix = `${cleanTool}-batch-`;
    const toolPrefix = `${cleanTool}-`;
    const lower = rest.toLowerCase();
    if (lower.startsWith(batchPrefix)) {
      rest = rest.slice(batchPrefix.length);
    } else if (lower.startsWith(toolPrefix)) {
      rest = rest.slice(toolPrefix.length);
    } else if (lower === cleanTool || lower === `${cleanTool}-batch`) {
      return null;
    }
    const redundantTail = `-${cleanTool}`;
    if (
      rest.toLowerCase().endsWith(redundantTail) &&
      rest.length > redundantTail.length
    ) {
      rest = rest.slice(0, -redundantTail.length);
    }
  }
  if (!rest || NUMERIC_SUFFIX_RE.test(rest)) return null;
  return rest.length > 32 ? `${rest.slice(0, 31)}…` : rest;
};

// Extracts structured metadata without ever exposing the raw LLM prompt text.
export const parseBackgroundNotification = (
  lcData: Record<string, unknown> | undefined,
  content: string,
  statusFallback?: string
): ParsedWakeNotification => {
  const fromText = extractWakeFromContent(content);
  const isBatch =
    readOptStr(lcData, ["kind"]) === "tool_batch" || fromText.isBatch;

  return {
    kind: isBatch ? "tool_batch" : "tool_run",
    runId:
      readOptStr(lcData, ["job_id", "run_id", "batch_id"]) ?? fromText.runId,
    tool: readOptStr(lcData, ["tool"]) ?? fromText.tool,
    status:
      readOptStr(lcData, ["status"]) ??
      statusFallback ??
      fromText.status ??
      "completed",
    durationS:
      readOptNum(lcData, ["duration_s", "elapsed_s"]) ?? fromText.durationS,
    completedCount:
      readOptNum(lcData, ["completed", "succeeded"]) ?? fromText.completedCount,
    totalCount: readOptNum(lcData, ["total"]) ?? fromText.totalCount,
    failedCount: readOptNum(lcData, ["failed"]),
  };
};
