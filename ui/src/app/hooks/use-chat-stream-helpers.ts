"use client";

import { useCallback, useRef, useState } from "react";
import type { Message } from "@langchain/langgraph-sdk";
import type { ActiveToolRun } from "@/msryzen/types";

export const RESUMABLE_SUBMIT_OPTIONS = {
  streamResumable: true,
  onDisconnect: "continue" as const,
};

export const EMPTY_ACTIVE_TOOL_RUNS: Readonly<Record<string, ActiveToolRun>> =
  {};

const NEW_THREAD_KEY = "__new__";

export type ParsedToolRunStarted = {
  toolCallId: string;
  run: ActiveToolRun;
};

export const parseToolRunStartedEvent = (
  event: Record<string, unknown>
): ParsedToolRunStarted | null => {
  if (event.type !== "tool_run_started") return null;
  const toolCallId =
    typeof event.tool_call_id === "string" ? event.tool_call_id : "";
  const runId = typeof event.run_id === "string" ? event.run_id : "";
  if (!toolCallId || !runId) return null;
  return {
    toolCallId,
    run: {
      runId,
      tool: typeof event.tool === "string" ? event.tool : "",
      kind: typeof event.kind === "string" ? event.kind : "tool_run",
      startedAt: typeof event.started_at === "string" ? event.started_at : "",
    },
  };
};

// Keeps rendered messages monotonic while an active stream is joining/running on the
// same thread so transient SDK replay/merge frames never flash a shortened history.
export const useMonotonicStreamMessages = (
  threadId: string | null,
  rawMessages: Message[],
  isStreamLoading: boolean
) => {
  const floorRef = useRef<{ threadId: string | null; messages: Message[] }>({
    threadId,
    messages: rawMessages,
  });

  const resetFloor = useCallback(() => {
    floorRef.current = { threadId: null, messages: [] };
  }, []);

  let messages = rawMessages;
  if (!threadId || floorRef.current.threadId !== threadId) {
    floorRef.current = { threadId, messages: rawMessages };
  } else if (
    isStreamLoading &&
    rawMessages.length < floorRef.current.messages.length
  ) {
    messages = floorRef.current.messages;
  } else {
    floorRef.current = { threadId, messages: rawMessages };
  }

  return { messages, resetFloor };
};

export const useThreadActiveToolRuns = (threadId: string | null) => {
  const [runsByThread, setRunsByThread] = useState<
    Record<string, Record<string, ActiveToolRun>>
  >({});

  const recordToolRunStarted = useCallback(
    (targetThreadId: string | null, started: ParsedToolRunStarted) => {
      const key = targetThreadId ?? NEW_THREAD_KEY;
      setRunsByThread((prev) => {
        const existing = prev[key];
        const prevRun = existing?.[started.toolCallId];
        if (
          prevRun &&
          prevRun.runId === started.run.runId &&
          prevRun.startedAt === started.run.startedAt
        ) {
          return prev;
        }
        return {
          ...prev,
          [key]: {
            ...existing,
            [started.toolCallId]: started.run,
          },
        };
      });
    },
    []
  );

  const migrateNewThreadToolRuns = useCallback((newThreadId: string) => {
    setRunsByThread((prev) => {
      const pending = prev[NEW_THREAD_KEY];
      if (!pending) return prev;
      const next = { ...prev };
      delete next[NEW_THREAD_KEY];
      next[newThreadId] = { ...pending, ...next[newThreadId] };
      return next;
    });
  }, []);

  const currentKey = threadId ?? NEW_THREAD_KEY;
  const activeToolRuns: Readonly<Record<string, ActiveToolRun>> =
    runsByThread[currentKey] ?? EMPTY_ACTIVE_TOOL_RUNS;

  return {
    activeToolRuns,
    recordToolRunStarted,
    migrateNewThreadToolRuns,
  };
};
