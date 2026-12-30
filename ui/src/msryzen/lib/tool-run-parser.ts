import { isRecord, readString } from "@/msryzen/api/parsers";

export type ToolRunOutputChip = {
  path: string;
  kind: string;
  bytes: number | null;
};

export type ToolRunSummary = {
  kind: "tool_run" | "tool_batch";
  tool: string;
  version: string | null;
  runId: string;
  status: string;
  mode: "foreground" | "background";
  durationS: number | null;
  errorCode: string | null;
  errorMessage: string | null;
  logPath: string | null;
  outputs: ToolRunOutputChip[];
  batchTotal: number | null;
  batchSucceeded: number | null;
  batchFailed: number | null;
};

const parseOutputList = (raw: unknown): ToolRunOutputChip[] => {
  if (!Array.isArray(raw)) return [];
  const chips: ToolRunOutputChip[] = [];
  for (const item of raw) {
    if (!isRecord(item) || typeof item.path !== "string" || !item.path) {
      continue;
    }
    const kind = readString(item.type ?? item.kind, "file");
    const bytes =
      typeof item.bytes === "number" && Number.isFinite(item.bytes)
        ? item.bytes
        : null;
    chips.push({ path: item.path, kind, bytes });
  }
  return chips;
};

const collectBatchOutputs = (rawRuns: unknown): ToolRunOutputChip[] => {
  if (!Array.isArray(rawRuns)) return [];
  const seen = new Set<string>();
  const chips: ToolRunOutputChip[] = [];
  for (const entry of rawRuns) {
    if (!isRecord(entry)) continue;
    for (const chip of parseOutputList(entry.outputs)) {
      if (!seen.has(chip.path)) {
        seen.add(chip.path);
        chips.push(chip);
      }
    }
  }
  return chips;
};

const readOptNumber = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;

const readOptString = (value: unknown): string | null =>
  typeof value === "string" && value.length > 0 ? value : null;

const parseJsonRecord = (
  rawResult: string | undefined
): Record<string, unknown> | null => {
  if (!rawResult || typeof rawResult !== "string") return null;
  const trimmed = rawResult.trim();
  if (!trimmed.startsWith("{")) return null;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    return isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
};

const parseBatchCounts = (
  parsed: Record<string, unknown>,
  isBatch: boolean
) => {
  if (!isBatch) {
    return {
      batchTotal: null,
      batchSucceeded: null,
      batchFailed: null,
    };
  }
  return {
    batchTotal: readOptNumber(parsed.total),
    batchSucceeded: readOptNumber(parsed.succeeded ?? parsed.completed),
    batchFailed: readOptNumber(parsed.failed),
  };
};

// Fails open to null when the tool output is not a structured run_tool JSON payload.
export const parseToolRunResult = (
  rawResult: string | undefined
): ToolRunSummary | null => {
  const parsed = parseJsonRecord(rawResult);
  if (!parsed) return null;
  const kind = parsed.kind;
  if (kind !== "tool_run" && kind !== "tool_batch") return null;
  const isBatch = kind === "tool_batch";
  const tool = readString(parsed.tool);
  const runId = readString(isBatch ? parsed.batch_id : parsed.run_id);
  if (!tool || !runId) return null;

  const outputs = isBatch
    ? collectBatchOutputs(parsed.runs)
    : parseOutputList(parsed.outputs);
  const defaultLog = isBatch ? null : `/runs/${runId}/run.log`;
  const logPath = readOptString(parsed.log) ?? defaultLog;

  return {
    kind,
    tool,
    version: readOptString(parsed.version),
    runId,
    status: readString(parsed.status, "unknown"),
    mode: parsed.mode === "background" ? "background" : "foreground",
    durationS: readOptNumber(parsed.duration_s ?? parsed.elapsed_s),
    errorCode: readOptString(parsed.error_code),
    errorMessage: readOptString(parsed.error_message ?? parsed.message),
    logPath,
    outputs,
    ...parseBatchCounts(parsed, isBatch),
  };
};
