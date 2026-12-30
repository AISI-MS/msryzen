import type { Message } from "@langchain/langgraph-sdk";
import type { ToolCall } from "@/app/types/types";
import { extractStringFromMessageContent } from "@/app/utils/utils";
import {
  isActiveLiveRunStatus,
  isToolResultError,
  type LiveRunUpdate,
  mergeLiveRunUpdate,
  parseBackgroundNotification,
  shouldHideToolCall,
} from "@/msryzen/lib/tool-display";
import {
  matchPendingApprovalCallIds,
  type NormalizedApprovalItem,
} from "@/msryzen/lib/hitl-protocol";
import { parseToolRunResult } from "@/msryzen/lib/tool-run-parser";
import type { BackgroundJobEntry } from "@/msryzen/types";

export type ProcessedChatEntry = {
  message: Message;
  toolCalls: ToolCall[];
  pendingApprovalCallIds?: Set<string>;
  isIntermediate?: boolean;
  compactTop?: boolean;
};

export type ActivityStep = {
  toolCall: ToolCall;
  isAwaitingApproval: boolean;
};

export type ChatFeedItem =
  | { kind: "message"; key: string; entry: ProcessedChatEntry }
  | { kind: "activity"; key: string; steps: ActivityStep[]; compactTop?: boolean };

export type FeedRenderBlock =
  | ChatFeedItem
  | {
      kind: "turn_process";
      key: string;
      items: ChatFeedItem[];
      phaseCount: number;
      stepCount: number;
      runToolNames: string[];
    };

const getVisibleCalls = (entry: ProcessedChatEntry): ToolCall[] =>
  entry.toolCalls.filter(
    (tc) => !shouldHideToolCall(tc.name) && tc.name !== "task"
  );

const hasFoldableToolCalls = (
  entry: ProcessedChatEntry,
  customUiMessageIds: ReadonlySet<string>
): boolean => {
  if (entry.message.type !== "ai") return false;
  if (entry.message.id && customUiMessageIds.has(entry.message.id)) return false;
  if (entry.toolCalls.some((tc) => tc.name === "task")) return false;

  return getVisibleCalls(entry).length > 0;
};

const isHiddenOnlyAiEntry = (
  entry: ProcessedChatEntry,
  customUiMessageIds: ReadonlySet<string>
): boolean => {
  if (entry.message.type !== "ai") return false;
  if (entry.message.id && customUiMessageIds.has(entry.message.id)) return false;
  if (entry.toolCalls.length === 0) return false;
  if (entry.toolCalls.some((tc) => tc.name === "task")) return false;
  if (getVisibleCalls(entry).length > 0) return false;
  return extractStringFromMessageContent(entry.message).trim().length === 0;
};

// Collapse consecutive foldable tool calls into a single ActivitySegment.
// When an AI turn carries both transitional prose and foldable tool calls,
// emit the prose as an intermediate message and fold its tool calls together
// with subsequent tool-only turns so the round reads as one continuous step.
export const segmentChatFeed = (
  entries: ProcessedChatEntry[],
  customUiMessageIds: ReadonlySet<string>
): ChatFeedItem[] => {
  const output: ChatFeedItem[] = [];
  let buffer: ProcessedChatEntry[] = [];
  let bufferCompactTop = false;

  const flush = () => {
    if (buffer.length === 0) return;
    const totalCalls = buffer.reduce(
      (sum, item) => sum + getVisibleCalls(item).length,
      0
    );
    if (totalCalls >= 2) {
      const steps: ActivityStep[] = [];
      for (const item of buffer) {
        for (const tc of getVisibleCalls(item)) {
          steps.push({
            toolCall: tc,
            isAwaitingApproval: Boolean(item.pendingApprovalCallIds?.has(tc.id)),
          });
        }
      }
      const firstId = buffer[0].message.id ?? steps[0]?.toolCall.id ?? "seg";
      output.push({
        kind: "activity",
        key: `activity-${firstId}`,
        steps,
        compactTop: bufferCompactTop,
      });
    } else {
      for (const item of buffer) {
        const keyBase = item.message.id ?? item.toolCalls[0]?.id ?? "tool";
        output.push({
          kind: "message",
          key: bufferCompactTop ? `tools-${keyBase}` : keyBase,
          entry: bufferCompactTop ? { ...item, compactTop: true } : item,
        });
      }
    }
    buffer = [];
    bufferCompactTop = false;
  };

  for (const entry of entries) {
    if (hasFoldableToolCalls(entry, customUiMessageIds)) {
      const text = extractStringFromMessageContent(entry.message).trim();
      if (text) {
        flush();
        const baseId = entry.message.id ?? entry.toolCalls[0]?.id ?? "ai";
        output.push({
          kind: "message",
          key: `${baseId}-prose`,
          entry: {
            ...entry,
            toolCalls: [],
            pendingApprovalCallIds: undefined,
            isIntermediate: true,
          },
        });
        buffer.push({
          ...entry,
          message: { ...entry.message, content: "" },
          isIntermediate: true,
        });
        bufferCompactTop = true;
      } else {
        buffer.push(entry);
      }
    } else if (isHiddenOnlyAiEntry(entry, customUiMessageIds)) {
      // Skip hidden-only tool turns (e.g. write_todos) without breaking foldable runs.
      continue;
    } else {
      flush();
      const key = entry.message.id ?? `msg-${output.length}`;
      output.push({ kind: "message", key, entry });
    }
  }
  flush();
  return output;
};

export type FeedTailState = {
  hasActiveRunningTool: boolean;
  isStreamingFinalProse: boolean;
  isLastItemUnfinished: boolean;
};

const hasRunningToolInEntry = (entry: ProcessedChatEntry): boolean =>
  entry.toolCalls.some(
    (tc) =>
      !shouldHideToolCall(tc.name) &&
      tc.status === "pending" &&
      !entry.pendingApprovalCallIds?.has(tc.id)
  );

export const isStepActiveRun = (
  tc: ToolCall,
  liveRunUpdates?: ReadonlyMap<string, LiveRunUpdate>
): boolean => {
  if (
    (tc.name !== "run_tool" && tc.name !== "run_background_command") ||
    !tc.result
  ) {
    return false;
  }
  const parsed = parseToolRunResult(tc.result);
  if (!parsed) return false;
  const live = parsed.runId ? liveRunUpdates?.get(parsed.runId) : undefined;
  const effectiveStatus =
    live && isActiveLiveRunStatus(parsed.status) ? live.status : parsed.status;
  return isActiveLiveRunStatus(effectiveStatus);
};

export const collectRunToolNames = (steps: readonly ActivityStep[]): string[] => {
  const counts = new Map<string, number>();
  for (const step of steps) {
    if (step.toolCall.name !== "run_tool") continue;
    const parsed = parseToolRunResult(step.toolCall.result);
    const argTool =
      typeof step.toolCall.args?.tool === "string"
        ? step.toolCall.args.tool.trim()
        : "";
    const name = parsed?.tool || argTool;
    if (!name) continue;
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  return Array.from(counts.entries()).map(([name, count]) =>
    count > 1 ? `${name} ×${count}` : name
  );
};

const isFinalAiReplyItem = (item: ChatFeedItem): boolean => {
  if (item.kind !== "message") return false;
  const { entry } = item;
  if (entry.message.type !== "ai" || entry.isIntermediate) return false;
  if (entry.toolCalls.length > 0) return false;
  return extractStringFromMessageContent(entry.message).trim().length > 0;
};

const hasItemAttention = (
  item: ChatFeedItem,
  isLoading: boolean,
  liveRunUpdates?: ReadonlyMap<string, LiveRunUpdate>
): boolean => {
  if (item.kind === "activity") {
    return item.steps.some(
      (step) =>
        step.isAwaitingApproval ||
        step.toolCall.status === "interrupted" ||
        (step.toolCall.status === "pending" && isLoading) ||
        isStepActiveRun(step.toolCall, liveRunUpdates)
    );
  }
  return item.entry.toolCalls.some(
    (tc) =>
      !shouldHideToolCall(tc.name) &&
      (item.entry.pendingApprovalCallIds?.has(tc.id) ||
        tc.status === "interrupted" ||
        (tc.status === "pending" && isLoading) ||
        isStepActiveRun(tc, liveRunUpdates))
  );
};

const summarizeProcessItems = (items: ChatFeedItem[]) => {
  let phaseCount = 0;
  let stepCount = 0;
  const allSteps: ActivityStep[] = [];
  for (const item of items) {
    if (item.kind === "activity") {
      phaseCount += 1;
      stepCount += item.steps.length;
      allSteps.push(...item.steps);
    } else if (item.entry.toolCalls.length > 0) {
      phaseCount += 1;
      const visible = getVisibleCalls(item.entry);
      stepCount += visible.length;
      for (const tc of visible) {
        allSteps.push({ toolCall: tc, isAwaitingApproval: false });
      }
    }
  }
  return {
    phaseCount: Math.max(phaseCount, 1),
    stepCount,
    runToolNames: collectRunToolNames(allSteps),
  };
};

// Collapse completed multi-phase assistant execution traces into a single
// expandable turn-level summary directly above the final scientific conclusion.
export const groupCompletedTurnProcesses = (
  items: ChatFeedItem[],
  isLoading: boolean,
  liveRunUpdates?: ReadonlyMap<string, LiveRunUpdate>
): FeedRenderBlock[] => {
  const blocks: FeedRenderBlock[] = [];
  let turnStart = 0;

  const flushTurn = (endExclusive: number) => {
    const slice = items.slice(turnStart, endExclusive);
    if (slice.length < 3) {
      blocks.push(...slice);
      return;
    }
    const last = slice[slice.length - 1];
    const processItems = slice.slice(0, -1);
    const hasCustomOrTask = processItems.some(
      (item) =>
        item.kind === "message" &&
        item.entry.toolCalls.some((tc) => tc.name === "task")
    );
    const canCollapse =
      isFinalAiReplyItem(last) &&
      !hasCustomOrTask &&
      !processItems.some((item) =>
        hasItemAttention(item, isLoading, liveRunUpdates)
      );
    if (!canCollapse) {
      blocks.push(...slice);
      return;
    }
    const stats = summarizeProcessItems(processItems);
    if (stats.stepCount === 0) {
      blocks.push(...slice);
      return;
    }
    blocks.push({
      kind: "turn_process",
      key: `turn-process-${processItems[0].key}`,
      items: processItems,
      ...stats,
    });
    blocks.push(last);
  };

  for (let i = 0; i < items.length; i += 1) {
    const item = items[i];
    if (item.kind === "message" && item.entry.message.type === "human") {
      flushTurn(i);
      blocks.push(item);
      turnStart = i + 1;
    }
  }
  flushTurn(items.length);
  return blocks;
};

export const deriveFeedTailState = (items: ChatFeedItem[]): FeedTailState => {
  let hasActiveRunningTool = false;
  for (const item of items) {
    if (item.kind === "activity") {
      if (
        item.steps.some(
          (step) => !step.isAwaitingApproval && step.toolCall.status === "pending"
        )
      ) {
        hasActiveRunningTool = true;
        break;
      }
    } else if (hasRunningToolInEntry(item.entry)) {
      hasActiveRunningTool = true;
      break;
    }
  }

  const last = items[items.length - 1];
  if (!last) {
    return {
      hasActiveRunningTool,
      isStreamingFinalProse: false,
      isLastItemUnfinished: false,
    };
  }
  if (last.kind === "activity") {
    return {
      hasActiveRunningTool,
      isStreamingFinalProse: false,
      isLastItemUnfinished: true,
    };
  }

  const { entry } = last;
  const text = extractStringFromMessageContent(entry.message).trim();
  const isFinalAiProse =
    entry.message.type === "ai" &&
    !entry.isIntermediate &&
    entry.toolCalls.length === 0 &&
    text.length > 0;
  const isLastItemUnfinished =
    entry.message.type === "human" ||
    (entry.message.type === "ai" &&
      (Boolean(entry.isIntermediate) ||
        (entry.toolCalls.length > 0 && text.length === 0)));

  return {
    hasActiveRunningTool,
    isStreamingFinalProse: isFinalAiProse,
    isLastItemUnfinished,
  };
};

type RawToolCallLike = {
  id?: string;
  function?: { name?: string; arguments?: unknown };
  name?: string;
  type?: string;
  args?: unknown;
  input?: unknown;
};

const parseRawToolArgs = (rawArgs: unknown): Record<string, unknown> => {
  if (typeof rawArgs === "string") {
    try {
      const decoded: unknown = JSON.parse(rawArgs);
      return decoded && typeof decoded === "object"
        ? (decoded as Record<string, unknown>)
        : {};
    } catch {
      return { raw: rawArgs };
    }
  }
  return rawArgs && typeof rawArgs === "object"
    ? (rawArgs as Record<string, unknown>)
    : {};
};

export const extractToolCallsFromAiMessage = (
  message: Extract<Message, { type: "ai" }>
): ToolCall[] => {
  const rawCalls: RawToolCallLike[] = [];
  if (Array.isArray(message.additional_kwargs?.tool_calls)) {
    rawCalls.push(...(message.additional_kwargs.tool_calls as RawToolCallLike[]));
  } else if (Array.isArray(message.tool_calls)) {
    rawCalls.push(
      ...message.tool_calls.filter((tc: { name?: string }) => tc.name !== "")
    );
  } else if (Array.isArray(message.content)) {
    rawCalls.push(
      ...(message.content as RawToolCallLike[]).filter(
        (block) => block.type === "tool_use"
      )
    );
  }
  return rawCalls.map((toolCall) => ({
    id: toolCall.id || `tool-${Math.random()}`,
    name: toolCall.function?.name || toolCall.name || toolCall.type || "unknown",
    args: parseRawToolArgs(
      toolCall.function?.arguments || toolCall.args || toolCall.input || {}
    ),
    status: "pending",
  }));
};

const applyBackgroundWakeMessage = (
  updates: Map<string, LiveRunUpdate>,
  message: Message
): void => {
  const kwargs = (message as { additional_kwargs?: Record<string, unknown> })
    .additional_kwargs;
  if (!kwargs || kwargs.lc_source !== "background_job") return;
  const parsed = parseBackgroundNotification(
    kwargs.lc_data && typeof kwargs.lc_data === "object"
      ? (kwargs.lc_data as Record<string, unknown>)
      : undefined,
    extractStringFromMessageContent(message),
    typeof kwargs.lc_status === "string" ? kwargs.lc_status : undefined
  );
  if (parsed.runId && parsed.status) {
    mergeLiveRunUpdate(updates, parsed.runId, {
      status: parsed.status,
      durationS: parsed.durationS,
      completedCount: parsed.completedCount,
      totalCount: parsed.totalCount,
      failedCount: parsed.failedCount,
    });
  }
};

export const collectLiveRunUpdates = (
  messages: Message[],
  backgroundJobs: Record<string, BackgroundJobEntry> | undefined
): Map<string, LiveRunUpdate> => {
  const updates = new Map<string, LiveRunUpdate>();
  for (const message of messages) {
    if (message.type === "human") {
      applyBackgroundWakeMessage(updates, message);
      continue;
    }
    if (
      message.type === "tool" &&
      (message.name === "check_run" || message.name === "cancel_run")
    ) {
      const parsed = parseToolRunResult(extractStringFromMessageContent(message));
      if (parsed?.runId && parsed.status) {
        mergeLiveRunUpdate(updates, parsed.runId, {
          status: parsed.status,
          durationS: parsed.durationS,
          completedCount: parsed.batchSucceeded,
          totalCount: parsed.batchTotal,
          failedCount: parsed.batchFailed,
        });
      }
    }
  }
  for (const job of Object.values(backgroundJobs ?? {})) {
    if (!job?.job_id || !job.status || isActiveLiveRunStatus(job.status)) {
      continue;
    }
    mergeLiveRunUpdate(updates, job.job_id, {
      status: job.status,
      durationS: null,
    });
  }
  return updates;
};

export const buildLiveUpdatesSignature = (
  updates: ReadonlyMap<string, LiveRunUpdate>
): string =>
  Array.from(updates.entries())
    .map(
      ([id, u]) =>
        `${id}:${u.status}:${u.completedCount ?? ""}:${u.totalCount ?? ""}`
    )
    .sort()
    .join("|");

export type ProcessedFeedEntry = ProcessedChatEntry & {
  showAvatar: boolean;
};

const attachToolResult = (
  messageMap: Map<string, { message: Message; toolCalls: ToolCall[] }>,
  message: Extract<Message, { type: "tool" }>
): void => {
  const toolCallId = message.tool_call_id;
  if (!toolCallId) return;
  const resultStr = extractStringFromMessageContent(message);
  const msgStatus = (message as { status?: string }).status;
  const resolvedStatus =
    msgStatus === "error" || isToolResultError(resultStr)
      ? ("error" as const)
      : ("completed" as const);
  for (const [, data] of messageMap.entries()) {
    const idx = data.toolCalls.findIndex((tc) => tc.id === toolCallId);
    if (idx === -1) continue;
    data.toolCalls[idx] = {
      ...data.toolCalls[idx],
      status: resolvedStatus,
      result: resultStr,
    };
    break;
  }
};

export const processMessagesForFeed = (
  messages: Message[],
  hasPendingApproval: boolean,
  approvalItems: NormalizedApprovalItem[]
): ProcessedFeedEntry[] => {
  const messageMap = new Map<
    string,
    { message: Message; toolCalls: ToolCall[] }
  >();
  for (const message of messages) {
    if (message.type === "ai") {
      messageMap.set(message.id!, {
        message,
        toolCalls: extractToolCallsFromAiMessage(message),
      });
    } else if (message.type === "tool") {
      attachToolResult(messageMap, message);
    } else if (message.type === "human") {
      messageMap.set(message.id!, { message, toolCalls: [] });
    }
  }

  const processedArray = Array.from(messageMap.values());
  let lastAiIndex = -1;
  for (let i = processedArray.length - 1; i >= 0; i -= 1) {
    if (processedArray[i].message.type === "ai") {
      lastAiIndex = i;
      break;
    }
  }

  const matchedCallIds =
    hasPendingApproval && lastAiIndex !== -1
      ? matchPendingApprovalCallIds(
          processedArray[lastAiIndex].toolCalls,
          approvalItems
        )
      : new Set<string>();

  return processedArray.map((data, index) => {
    const prevMessage = index > 0 ? processedArray[index - 1].message : null;
    const isMatchedTurn = index === lastAiIndex && matchedCallIds.size > 0;
    const toolCalls = isMatchedTurn
      ? data.toolCalls.map((tc) =>
          matchedCallIds.has(tc.id)
            ? { ...tc, status: "interrupted" as const }
            : tc
        )
      : data.toolCalls;
    return {
      ...data,
      toolCalls,
      pendingApprovalCallIds: isMatchedTurn ? matchedCallIds : undefined,
      showAvatar: data.message.type !== prevMessage?.type,
    };
  });
};
