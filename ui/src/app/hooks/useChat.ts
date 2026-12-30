"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useStream } from "@langchain/langgraph-sdk/react";
import {
  type Message,
  type Assistant,
  type Checkpoint,
} from "@langchain/langgraph-sdk";
import { v4 as uuidv4 } from "uuid";
import { toast } from "sonner";
import type { UseStreamThread } from "@langchain/langgraph-sdk/react";
import type { TodoItem } from "@/app/types/types";
import { getConfig } from "@/lib/config";
import { useClient } from "@/providers/ClientProvider";
import { useQueryState } from "nuqs";
import { useApprovalMode } from "@/msryzen/hooks/use-approval-mode";
import { useBackgroundJobSync } from "@/msryzen/hooks/use-background-job-sync";
import { useWakeStreamSession } from "@/msryzen/hooks/use-wake-stream-session";
import { extractStringFromMessageContent } from "@/app/utils/utils";
import {
  parseToolRunStartedEvent,
  RESUMABLE_SUBMIT_OPTIONS,
  useMonotonicStreamMessages,
  useThreadActiveToolRuns,
} from "@/app/hooks/use-chat-stream-helpers";
import type { BackgroundJobEntry, RubricStatus } from "@/msryzen/types";

const RUBRIC_TERMINAL_STATUSES = new Set<string>([
  "satisfied",
  "max_iterations_reached",
  "failed",
  "grader_error",
]);

const RUBRIC_TERMINAL_OR_LOOP_STATUSES = new Set<string>([
  ...RUBRIC_TERMINAL_STATUSES,
  "needs_revision",
]);

const THREAD_TITLE_MAX_CHARS = 60;

const isRubricStatus = (value: unknown): value is RubricStatus =>
  typeof value === "string" &&
  (value === "active" || RUBRIC_TERMINAL_OR_LOOP_STATUSES.has(value));

const buildThreadTitle = (content: string): string => {
  const compact = content.replace(/\s+/g, " ").trim();
  if (!compact) return "";
  if (compact.length <= THREAD_TITLE_MAX_CHARS) return compact;
  return `${compact.slice(0, THREAD_TITLE_MAX_CHARS - 3)}...`;
};

const isNotFoundError = (err: unknown): boolean => {
  if (typeof err === "object" && err !== null) {
    const rec = err as { status?: unknown; statusCode?: unknown };
    if (rec.status === 404 || rec.statusCode === 404) return true;
  }
  return err instanceof Error && /^HTTP 404\b/.test(err.message);
};

const resolveRubricIterations = (
  isLocallyCleared: boolean,
  isLoading: boolean,
  matchingEvent: StreamRubricEvent | null,
  stateIterations: unknown
): number => {
  if (isLocallyCleared) return 0;
  if (isLoading && typeof matchingEvent?.iterations === "number") {
    return matchingEvent.iterations;
  }
  if (typeof stateIterations === "number") return stateIterations;
  return matchingEvent?.iterations ?? 0;
};

export type StateType = {
  messages: Message[];
  todos: TodoItem[];
  files: Record<string, string>;
  background_jobs?: Record<string, BackgroundJobEntry>;
  rubric?: string | null;
  _rubric_status?: RubricStatus | null;
  _rubric_iterations?: number;
  email?: {
    id?: string;
    subject?: string;
    page_content?: string;
  };
  ui?: any;
};

type StreamRubricEvent = {
  threadId: string | null;
  status: RubricStatus;
  iterations?: number;
};

export function useChat({
  activeAssistant,
  onHistoryRevalidate,
  thread,
}: {
  activeAssistant: Assistant | null;
  onHistoryRevalidate?: () => void;
  thread?: UseStreamThread<StateType>;
}) {
  const [threadId, setThreadId] = useQueryState("threadId");
  const threadIdRef = useRef<string | null>(threadId ?? null);
  useEffect(() => {
    threadIdRef.current = threadId ?? null;
  }, [threadId]);
  const [workspaceId] = useQueryState("workspace");
  const [streamRubricEvent, setStreamRubricEvent] =
    useState<StreamRubricEvent | null>(null);
  const [clearedRubricThreads, setClearedRubricThreads] = useState<Set<string>>(
    () => new Set()
  );
  const { activeToolRuns, recordToolRunStarted, migrateNewThreadToolRuns } =
    useThreadActiveToolRuns(threadId ?? null);

  const markThreadRubricCleared = useCallback((key: string) => {
    setClearedRubricThreads((prev) => {
      if (prev.has(key)) return prev;
      const next = new Set(prev);
      next.add(key);
      return next;
    });
  }, []);

  const unmarkThreadRubricCleared = useCallback((key: string) => {
    setClearedRubricThreads((prev) => {
      if (!prev.has(key)) return prev;
      const next = new Set(prev);
      next.delete(key);
      return next;
    });
  }, []);
  const client = useClient();
  const config = getConfig();
  const deploymentUrl = config?.deploymentUrl ?? "";
  const apiKey =
    config?.langsmithApiKey ||
    process.env.NEXT_PUBLIC_LANGSMITH_API_KEY ||
    "";

  const {
    approvalMode,
    setApprovalMode,
    bindNewThread,
    isHydrating: isApprovalModeHydrating,
    resolveApprovalMode,
  } = useApprovalMode(threadId, client, workspaceId);

  const wakeSession = useWakeStreamSession<StateType>({
    client,
    threadId: threadId ?? null,
    externalThread: thread,
    onThreadCreated: (newThreadId) => {
      threadIdRef.current = newThreadId;
      unmarkThreadRubricCleared("__new__");
      migrateNewThreadToolRuns(newThreadId);
      setStreamRubricEvent((prev) =>
        prev && prev.threadId === null
          ? { ...prev, threadId: newThreadId }
          : prev
      );
      bindNewThread(newThreadId);
      setThreadId(newThreadId);
    },
    onHistoryRevalidate,
  });

  const buildRunConfig = useCallback(
    (modeOverride?: typeof approvalMode) => {
      const baseConfig = activeAssistant?.config ?? {};
      const baseConfigurable =
        baseConfig.configurable && typeof baseConfig.configurable === "object"
          ? baseConfig.configurable
          : {};
      return {
        ...baseConfig,
        // Each model turn executes ~9 LangGraph middleware nodes; keep recursion_limit well above
        // ModelCallLimitMiddleware(run_limit=150) + rubric grading iterations so runs end gracefully
        // instead of hitting GraphRecursionError (matches runtime/worker.py).
        recursion_limit: 2500,
        configurable: {
          ...baseConfigurable,
          approval_mode: modeOverride ?? approvalMode,
        },
      };
    },
    [activeAssistant?.config, approvalMode]
  );

  const stream = useStream<StateType>({
    assistantId: activeAssistant?.assistant_id || "",
    client: client ?? undefined,
    // Active-run attachment is managed explicitly via useBackgroundJobSync with
    // live tail joining so SDK mount reconnection never replays from Last-Event-ID -1.
    reconnectOnMount: false,
    threadId: threadId ?? null,
    onThreadId: wakeSession.handleThreadId,
    defaultHeaders: { "x-auth-scheme": "langsmith" },
    // Enable fetching state history when switching to existing threads
    fetchStateHistory: true,
    // Revalidate thread list when stream finishes, errors, or creates new thread
    onFinish: wakeSession.handleFinish,
    onError: wakeSession.handleError,
    onCreated: wakeSession.handleRunCreated,
    onStop: wakeSession.handleStop,
    onCustomEvent: (data) => {
      if (typeof data !== "object" || data === null) return;
      const event = data as Record<string, unknown>;
      const toolStarted = parseToolRunStartedEvent(event);
      if (toolStarted) {
        recordToolRunStarted(threadIdRef.current, toolStarted);
        return;
      }
      if (event.type === "rubric_evaluation_start") {
        unmarkThreadRubricCleared(threadIdRef.current ?? "__new__");
        setStreamRubricEvent({
          threadId: threadIdRef.current,
          status: "active",
          iterations:
            typeof event.iteration === "number" ? event.iteration : undefined,
        });
      } else if (
        event.type === "rubric_evaluation_end" &&
        isRubricStatus(event.result)
      ) {
        unmarkThreadRubricCleared(threadIdRef.current ?? "__new__");
        setStreamRubricEvent({
          threadId: threadIdRef.current,
          status: event.result,
          iterations:
            typeof event.iteration === "number"
              ? event.iteration + 1
              : undefined,
        });
      }
    },
    experimental_thread: wakeSession.managedThread,
  });

  const { messages: effectiveMessages, resetFloor: resetMessageFloor } =
    useMonotonicStreamMessages(
      threadId ?? null,
      stream.messages,
      stream.isLoading
    );

  const { isAttachingActiveRun } = useBackgroundJobSync({
    threadId: threadId ?? null,
    client,
    deploymentUrl,
    apiKey,
    backgroundJobs: stream.values.background_jobs,
    stream,
    session: wakeSession,
    onHistoryRevalidate,
  });

  const currentThreadKey = threadId ?? "__new__";
  const isLocallyCleared = clearedRubricThreads.has(currentThreadKey);
  const rawRubric =
    !isLocallyCleared && typeof stream.values.rubric === "string"
      ? stream.values.rubric.trim()
      : "";
  const matchingEvent =
    !isLocallyCleared &&
    streamRubricEvent &&
    streamRubricEvent.threadId === (threadId ?? null)
      ? streamRubricEvent
      : null;

  let rubricStatus: RubricStatus | null = null;
  if (!isLocallyCleared) {
    if (matchingEvent && stream.isLoading && rawRubric) {
      rubricStatus = matchingEvent.status;
    } else if (isRubricStatus(stream.values._rubric_status) && rawRubric) {
      rubricStatus = stream.values._rubric_status;
    } else if (matchingEvent && rawRubric) {
      rubricStatus = matchingEvent.status;
    } else if (rawRubric) {
      rubricStatus = "active";
    }
  }

  const rubricIterations = resolveRubricIterations(
    isLocallyCleared,
    stream.isLoading,
    matchingEvent,
    stream.values._rubric_iterations
  );

  const sendMessage = useCallback(
    (content: string, options?: { rubric?: string | null }) => {
      const newMessage: Message = { id: uuidv4(), type: "human", content };
      const metadata: Record<string, string> = { approval_mode: approvalMode };
      if (workspaceId) metadata.workspace_id = workspaceId;
      if (!threadId) {
        const title = buildThreadTitle(content);
        if (title) metadata.title = title;
      }
      const submitInput: Partial<StateType> = { messages: [newMessage] };
      const optimisticRubric: Partial<StateType> = {};
      if (options?.rubric !== undefined) {
        const cleanRubric = (options.rubric ?? "").trim();
        submitInput.rubric = cleanRubric;
        optimisticRubric.rubric = cleanRubric;
        optimisticRubric._rubric_status = undefined;
        optimisticRubric._rubric_iterations = 0;
        if (cleanRubric) {
          unmarkThreadRubricCleared(currentThreadKey);
          setStreamRubricEvent({
            threadId: threadIdRef.current,
            status: "active",
            iterations: 0,
          });
        } else {
          markThreadRubricCleared(currentThreadKey);
          setStreamRubricEvent(null);
        }
      } else {
        const isTerminalRubric =
          rubricStatus !== null && RUBRIC_TERMINAL_STATUSES.has(rubricStatus);
        const hasStickyTerminal =
          isRubricStatus(stream.values._rubric_status) &&
          RUBRIC_TERMINAL_STATUSES.has(stream.values._rubric_status);
        if (isTerminalRubric || hasStickyTerminal || isLocallyCleared) {
          submitInput.rubric = "";
          optimisticRubric.rubric = "";
          optimisticRubric._rubric_status = undefined;
          optimisticRubric._rubric_iterations = 0;
          setStreamRubricEvent(null);
        }
      }
      resetMessageFloor();
      stream.submit(submitInput, {
        ...RESUMABLE_SUBMIT_OPTIONS,
        optimisticValues: (prev) => ({
          messages: [...(prev.messages ?? []), newMessage],
          ...optimisticRubric,
        }),
        config: buildRunConfig(),
        // Becomes the thread's metadata when this message creates the thread.
        metadata,
      });
      // Update thread list immediately when sending a message
      onHistoryRevalidate?.();
    },
    [
      stream,
      resetMessageFloor,
      buildRunConfig,
      onHistoryRevalidate,
      workspaceId,
      approvalMode,
      threadId,
      currentThreadKey,
      rubricStatus,
      isLocallyCleared,
      markThreadRubricCleared,
      unmarkThreadRubricCleared,
    ]
  );

  const clearRubric = useCallback(async () => {
    const targetThreadId = threadId ?? null;
    const targetKey = targetThreadId ?? "__new__";
    const previousEvent = streamRubricEvent;
    setStreamRubricEvent(null);
    markThreadRubricCleared(targetKey);
    if (!targetThreadId || !client) return;
    try {
      await client.threads.updateState(targetThreadId, {
        values: { rubric: "" },
      });
    } catch (err) {
      if (isNotFoundError(err)) {
        // Ignore only threads not yet checkpointed; surface real server/network failures.
        return;
      }
      unmarkThreadRubricCleared(targetKey);
      if (previousEvent && previousEvent.threadId === targetThreadId) {
        setStreamRubricEvent(previousEvent);
      }
      const message = err instanceof Error ? err.message : String(err);
      toast.error(message);
    }
  }, [
    client,
    threadId,
    streamRubricEvent,
    markThreadRubricCleared,
    unmarkThreadRubricCleared,
  ]);

  const runSingleStep = useCallback(
    (
      messages: Message[],
      checkpoint?: Checkpoint,
      isRerunningSubagent?: boolean,
      optimisticMessages?: Message[]
    ) => {
      resetMessageFloor();
      if (checkpoint) {
        stream.submit(undefined, {
          ...RESUMABLE_SUBMIT_OPTIONS,
          ...(optimisticMessages
            ? { optimisticValues: { messages: optimisticMessages } }
            : {}),
          config: buildRunConfig(),
          checkpoint: checkpoint,
          ...(isRerunningSubagent
            ? { interruptAfter: ["tools"] }
            : { interruptBefore: ["tools"] }),
        });
      } else {
        stream.submit(
          { messages },
          {
            ...RESUMABLE_SUBMIT_OPTIONS,
            config: buildRunConfig(),
            interruptBefore: ["tools"],
          }
        );
      }
    },
    [stream, resetMessageFloor, buildRunConfig]
  );

  const setFiles = useCallback(
    async (files: Record<string, string>) => {
      if (!threadId) return;
      // TODO: missing a way how to revalidate the internal state
      // I think we do want to have the ability to externally manage the state
      await client.threads.updateState(threadId, { values: { files } });
    },
    [client, threadId]
  );

  const continueStream = useCallback(
    (hasTaskToolCall?: boolean) => {
      stream.submit(undefined, {
        ...RESUMABLE_SUBMIT_OPTIONS,
        config: buildRunConfig(),
        ...(hasTaskToolCall
          ? { interruptAfter: ["tools"] }
          : { interruptBefore: ["tools"] }),
      });
      // Update thread list when continuing stream
      onHistoryRevalidate?.();
    },
    [stream, buildRunConfig, onHistoryRevalidate]
  );

  const markCurrentThreadAsResolved = useCallback(() => {
    stream.submit(null, {
      ...RESUMABLE_SUBMIT_OPTIONS,
      command: { goto: "__end__", update: null },
    });
    // Update thread list when marking thread as resolved
    onHistoryRevalidate?.();
  }, [stream, onHistoryRevalidate]);

  const resumeInterrupt = useCallback(
    (value: any) => {
      // Await any in-flight thread metadata hydration so HumanInTheLoopMiddleware's `when`
      // predicate evaluates identically on resume even if clicked right after opening a tab.
      void resolveApprovalMode().then((resolvedMode) => {
        stream.submit(null, {
          ...RESUMABLE_SUBMIT_OPTIONS,
          command: { resume: value },
          config: buildRunConfig(resolvedMode),
        });
        // Update thread list when resuming from interrupt
        onHistoryRevalidate?.();
      });
    },
    [stream, resolveApprovalMode, buildRunConfig, onHistoryRevalidate]
  );

  const stopStream = useCallback(() => {
    wakeSession.stopActiveRun();
  }, [wakeSession]);

  const headNext = wakeSession.managedThread.data?.[0]?.next;
  const canResumeCheckpoint = Array.isArray(headNext) && headNext.length > 0;
  const lastStreamMessage = effectiveMessages[effectiveMessages.length - 1];
  const lastHumanRetryText =
    lastStreamMessage?.type === "human"
      ? extractStringFromMessageContent(lastStreamMessage).trim()
      : "";

  // Prefer checkpoint resume (input: null) so retried turns never duplicate the user prompt;
  // fall back to resending the last human prompt only when no server checkpoint exists.
  const retryLastTurn = useCallback(async () => {
    if (!activeAssistant || stream.isLoading || wakeSession.isStoppingStream) {
      return;
    }
    const targetThreadId = threadIdRef.current;
    let shouldResume = canResumeCheckpoint;
    if (targetThreadId && !shouldResume) {
      try {
        const refreshed = await wakeSession.managedThread.mutate(targetThreadId);
        const refreshedNext = refreshed?.[0]?.next;
        shouldResume = Array.isArray(refreshedNext) && refreshedNext.length > 0;
      } catch {
        shouldResume = false;
      }
    }
    if (shouldResume && targetThreadId) {
      const resolvedMode = await resolveApprovalMode();
      stream.submit(null, {
        ...RESUMABLE_SUBMIT_OPTIONS,
        config: buildRunConfig(resolvedMode),
      });
      onHistoryRevalidate?.();
      return;
    }
    if (lastHumanRetryText) {
      sendMessage(lastHumanRetryText);
    }
  }, [
    activeAssistant,
    stream,
    wakeSession,
    canResumeCheckpoint,
    resolveApprovalMode,
    buildRunConfig,
    onHistoryRevalidate,
    lastHumanRetryText,
    sendMessage,
  ]);

  const isLoading = stream.isLoading || wakeSession.isStoppingStream;
  const canRetryLastTurn =
    Boolean(activeAssistant) &&
    !isLoading &&
    (canResumeCheckpoint ||
      Boolean(lastHumanRetryText) ||
      Boolean(stream.error && threadId));

  return {
    stream,
    todos: stream.values.todos ?? [],
    files: stream.values.files ?? {},
    email: stream.values.email,
    ui: stream.values.ui,
    rubric: rawRubric,
    rubricStatus,
    rubricIterations,
    clearRubric,
    setFiles,
    messages: effectiveMessages,
    isLoading,
    isAttachingActiveRun,
    activeToolRuns,
    isStopping: wakeSession.isStoppingStream,
    isThreadLoading: stream.isThreadLoading,
    interrupt: wakeSession.isStoppingStream ? undefined : stream.interrupt,
    getMessagesMetadata: stream.getMessagesMetadata,
    sendMessage,
    runSingleStep,
    continueStream,
    stopStream,
    retryLastTurn,
    canResumeCheckpoint,
    canRetryLastTurn,
    markCurrentThreadAsResolved,
    resumeInterrupt,
    approvalMode,
    setApprovalMode,
    isApprovalModeHydrating,
  };
}
