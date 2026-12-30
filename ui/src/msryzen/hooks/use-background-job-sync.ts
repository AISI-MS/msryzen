"use client";

import { type MutableRefObject, useEffect, useRef, useState } from "react";
import type { Client, Run } from "@langchain/langgraph-sdk";
import {
  type LifecycleSseEvent,
  subscribeThreadLifecycle,
} from "@/msryzen/api/lifecycle-sse";
import {
  type StreamBinding,
  type WakeStreamSession,
  useThreadHistoryState,
  useWakeStreamSession,
} from "@/msryzen/hooks/use-wake-stream-session";
import type { BackgroundJobEntry } from "@/msryzen/types";

export { useThreadHistoryState, useWakeStreamSession };
export type { BackgroundJobEntry, WakeStreamSession };

type UseBackgroundJobSyncArgs<TState extends Record<string, unknown>> = {
  threadId: string | null;
  client: Client | null | undefined;
  deploymentUrl: string;
  apiKey?: string;
  backgroundJobs: Record<string, BackgroundJobEntry> | undefined;
  stream: Omit<StreamBinding, "threadId">;
  session: WakeStreamSession<TState>;
  onHistoryRevalidate?: () => void;
};

type WakeCandidateArgs = {
  run: Run;
  localSubmitted: ReadonlySet<string>;
  backgroundJobs: Record<string, BackgroundJobEntry> | undefined;
  isLiveEvent: boolean;
};

type LifecyclePayload = {
  runId: string;
  status?: string;
};

type WakeSyncRefs = {
  handledRunsRef: MutableRefObject<Set<string>>;
  inFlightRunRef: MutableRefObject<string | null>;
  isLoadingRef: MutableRefObject<boolean>;
  backgroundJobsRef: MutableRefObject<
    Record<string, BackgroundJobEntry> | undefined
  >;
  localSubmittedRunIdsRef: MutableRefObject<Set<string>>;
  joinStreamRef: MutableRefObject<(runId: string) => Promise<boolean>>;
  onWakeRefreshRef: MutableRefObject<() => Promise<boolean>>;
  revalidateRef: MutableRefObject<(() => void) | undefined>;
};

type WakeSyncSessionArgs = {
  threadId: string;
  client: Client;
  deploymentUrl: string;
  apiKey?: string;
  signal: AbortSignal;
  refs: WakeSyncRefs;
};

const WAKE_RUN_SOURCE = "background_job_wake";
const THREAD_SWITCH_ATTACH_DEBOUNCE_MS = 80;
const ACTIVE_RUN_STATUSES = new Set<string>(["pending", "running"]);
const TERMINAL_RUN_STATUSES = new Set<string>([
  "success",
  "error",
  "interrupted",
  "timeout",
]);

const hasPendingJobs = (
  jobs: Record<string, BackgroundJobEntry> | undefined
): boolean => {
  if (!jobs) return false;
  return Object.values(jobs).some(
    (job) => job.status === "running" || !job.notified
  );
};

const parseLifecycleFrame = (
  frame: LifecycleSseEvent
): LifecyclePayload | null => {
  if (frame.event !== "run_status" && frame.event !== "metadata") return null;
  try {
    const parsed: unknown = JSON.parse(frame.data);
    if (!parsed || typeof parsed !== "object") return null;
    const record = parsed as Record<string, unknown>;
    if (typeof record.run_id !== "string" || record.run_id.length === 0) {
      return null;
    }
    const status =
      typeof record.status === "string" ? record.status : undefined;
    return { runId: record.run_id, status };
  } catch {
    return null;
  }
};

const isJobAlreadyNotified = (
  run: Run,
  jobs: Record<string, BackgroundJobEntry> | undefined
): boolean => {
  const jobId = run.metadata?.job_id;
  if (typeof jobId !== "string" || !jobs) return false;
  const entry = jobs[jobId];
  return Boolean(entry && entry.status !== "running" && entry.notified);
};

const isWakeRunCandidate = (args: WakeCandidateArgs): boolean => {
  const { run, localSubmitted, backgroundJobs, isLiveEvent } = args;
  if (localSubmitted.has(run.run_id)) return false;

  const source = run.metadata?.source;
  if (source === WAKE_RUN_SOURCE) {
    return !isJobAlreadyNotified(run, backgroundJobs);
  }
  if (typeof source === "string") {
    return false;
  }
  // Pre-metadata server fallback: only trust live SSE runs or currently active runs.
  if (isLiveEvent) return true;
  return ACTIVE_RUN_STATUSES.has(run.status);
};

const fetchRunById = async (
  client: Client,
  threadId: string,
  runId: string
): Promise<Run | null> => {
  try {
    return await client.runs.get(threadId, runId);
  } catch {
    try {
      const runs = await client.runs.list(threadId, { limit: 5 });
      return runs.find((item) => item.run_id === runId) ?? null;
    } catch {
      return null;
    }
  }
};

const createWakeSyncSession = (args: WakeSyncSessionArgs) => {
  const { threadId, client, deploymentUrl, apiKey, signal, refs } = args;
  const verifyingRuns = new Set<string>();
  let catchUpInFlight = false;
  let pendingCatchUp = false;

  const joinActiveWakeRun = async (runId: string): Promise<boolean> => {
    refs.revalidateRef.current?.();
    const joined = await refs.joinStreamRef.current(runId);
    if (joined) return true;
    if (signal.aborted) return false;
    return refs.onWakeRefreshRef.current();
  };

  const executeWakeRun = async (run: Run): Promise<boolean> => {
    if (ACTIVE_RUN_STATUSES.has(run.status)) {
      return joinActiveWakeRun(run.run_id);
    }
    if (TERMINAL_RUN_STATUSES.has(run.status)) {
      return refs.onWakeRefreshRef.current();
    }
    return false;
  };

  const dispatchWakeRun = async (run: Run): Promise<void> => {
    if (
      signal.aborted ||
      refs.isLoadingRef.current ||
      refs.handledRunsRef.current.has(run.run_id)
    ) {
      return;
    }
    if (refs.inFlightRunRef.current !== null) {
      if (refs.inFlightRunRef.current !== run.run_id) {
        pendingCatchUp = true;
      }
      return;
    }
    refs.inFlightRunRef.current = run.run_id;
    try {
      const completed = await executeWakeRun(run);
      if (completed && !signal.aborted) {
        refs.handledRunsRef.current.add(run.run_id);
      }
    } catch {
      // Transient join/refresh failures remain unhandled so reconnect can retry.
    } finally {
      if (refs.inFlightRunRef.current === run.run_id) {
        refs.inFlightRunRef.current = null;
      }
      if (pendingCatchUp && !signal.aborted) {
        pendingCatchUp = false;
        void catchUpWakeRuns().catch(() => undefined);
      }
    }
  };

  const catchUpWakeRuns = async (): Promise<void> => {
    if (signal.aborted || refs.isLoadingRef.current || catchUpInFlight) return;
    catchUpInFlight = true;
    try {
      const runs = await client.runs.list(threadId, { limit: 10 });
      if (signal.aborted || !runs.length) return;
      const candidates = runs.filter(
        (run) =>
          !refs.handledRunsRef.current.has(run.run_id) &&
          isWakeRunCandidate({
            run,
            localSubmitted: refs.localSubmittedRunIdsRef.current,
            backgroundJobs: refs.backgroundJobsRef.current,
            isLiveEvent: false,
          })
      );
      const target =
        candidates.find((run) => ACTIVE_RUN_STATUSES.has(run.status)) ??
        candidates[0];
      if (target) await dispatchWakeRun(target);
    } catch {
      // Transient catch-up failures recover on next SSE event or reconnect.
    } finally {
      catchUpInFlight = false;
    }
  };

  const handleLifecycleEvent = async (
    frame: LifecycleSseEvent
  ): Promise<void> => {
    const payload = parseLifecycleFrame(frame);
    if (!payload || signal.aborted || refs.isLoadingRef.current) return;
    if (
      verifyingRuns.has(payload.runId) ||
      refs.handledRunsRef.current.has(payload.runId) ||
      refs.localSubmittedRunIdsRef.current.has(payload.runId)
    ) {
      return;
    }
    verifyingRuns.add(payload.runId);
    try {
      const run = await fetchRunById(client, threadId, payload.runId);
      if (!run || signal.aborted) return;
      const isWake = isWakeRunCandidate({
        run,
        localSubmitted: refs.localSubmittedRunIdsRef.current,
        backgroundJobs: refs.backgroundJobsRef.current,
        isLiveEvent: true,
      });
      if (isWake) await dispatchWakeRun(run);
    } catch {
      // Transient event/refresh errors recover on next SSE event or reconnect.
    } finally {
      verifyingRuns.delete(payload.runId);
    }
  };

  const start = (): void => {
    void subscribeThreadLifecycle({
      deploymentUrl,
      threadId,
      apiKey,
      signal,
      onEvent: (frame) => {
        void handleLifecycleEvent(frame).catch(() => undefined);
      },
      onOpen: () => {
        void catchUpWakeRuns().catch(() => undefined);
      },
    });
  };

  return { start, catchUpWakeRuns };
};

const findAttachableActiveRun = (
  runs: readonly Run[],
  localSubmitted: ReadonlySet<string>,
  handledRuns: ReadonlySet<string>
): Run | null =>
  runs.find(
    (run) =>
      ACTIVE_RUN_STATUSES.has(run.status) &&
      !localSubmitted.has(run.run_id) &&
      !handledRuns.has(run.run_id)
  ) ?? null;

const waitForHistoryReady = (
  isThreadLoadingRef: MutableRefObject<boolean>,
  waitersRef: MutableRefObject<Set<() => void>>,
  signal: AbortSignal
): Promise<void> => {
  if (!isThreadLoadingRef.current || signal.aborted) {
    return Promise.resolve();
  }
  return new Promise<void>((resolve) => {
    const onDone = () => {
      waitersRef.current.delete(onDone);
      signal.removeEventListener("abort", onDone);
      resolve();
    };
    waitersRef.current.add(onDone);
    signal.addEventListener("abort", onDone, { once: true });
  });
};

type ActiveRunAttachArgs = {
  threadId: string;
  client: Client;
  signal: AbortSignal;
  refs: WakeSyncRefs;
  waitForHistory: () => Promise<void>;
};

const isAttachBlocked = (signal: AbortSignal, refs: WakeSyncRefs): boolean =>
  signal.aborted ||
  refs.isLoadingRef.current ||
  refs.inFlightRunRef.current !== null;

// Reattaches to any active server-side run (e.g. opened in a new tab or launched externally)
// without keeping a persistent lifecycle SSE socket open when no background jobs are pending.
const attachActiveThreadRun = async (
  args: ActiveRunAttachArgs
): Promise<void> => {
  const { threadId, client, signal, refs, waitForHistory } = args;
  if (isAttachBlocked(signal, refs)) return;
  try {
    const runs = await client.runs.list(threadId, { limit: 5 });
    if (isAttachBlocked(signal, refs)) return;
    const activeRun = findAttachableActiveRun(
      runs,
      refs.localSubmittedRunIdsRef.current,
      refs.handledRunsRef.current
    );
    if (!activeRun) return;

    // Wait for the in-flight history snapshot before joining live at the tail so
    // StreamManager receives the full message history as its initialValues.
    await waitForHistory();
    if (isAttachBlocked(signal, refs)) return;

    refs.inFlightRunRef.current = activeRun.run_id;
    try {
      refs.revalidateRef.current?.();
      const joined = await refs.joinStreamRef.current(activeRun.run_id);
      if (joined && !signal.aborted) {
        refs.handledRunsRef.current.add(activeRun.run_id);
      } else if (!joined && !signal.aborted) {
        await refs.onWakeRefreshRef.current();
      }
    } finally {
      if (refs.inFlightRunRef.current === activeRun.run_id) {
        refs.inFlightRunRef.current = null;
      }
    }
  } catch {
    // Transient network errors leave the thread on its latest persisted snapshot.
  }
};

export type BackgroundJobSyncResult = {
  isAttachingActiveRun: boolean;
};

type UseActiveRunAttachmentArgs = {
  threadId: string | null;
  client: Client | null | undefined;
  isStreamLoading: boolean;
  isThreadLoading: boolean;
  currentVisitKey: string | null;
  isThreadSwitchRef: MutableRefObject<boolean>;
  refs: WakeSyncRefs;
};

// Probes active runs in parallel with thread history so active tools never flash "stopped".
const useActiveRunAttachment = (args: UseActiveRunAttachmentArgs): boolean => {
  const {
    threadId,
    client,
    isStreamLoading,
    isThreadLoading,
    currentVisitKey,
    isThreadSwitchRef,
    refs,
  } = args;
  const { localSubmittedRunIdsRef } = refs;
  const [resolvedVisitKey, setResolvedVisitKey] = useState<string | null>(null);
  const probedVisitKeyRef = useRef<string | null>(null);
  const threadAbortRef = useRef<AbortController | null>(null);
  const isThreadLoadingRef = useRef(isThreadLoading);
  isThreadLoadingRef.current = isThreadLoading;
  const historyReadyWaitersRef = useRef<Set<() => void>>(new Set());
  const refsRef = useRef(refs);
  refsRef.current = refs;

  useEffect(() => {
    if (isThreadLoading) return;
    const waiters = Array.from(historyReadyWaitersRef.current);
    historyReadyWaitersRef.current.clear();
    for (const resolve of waiters) resolve();
  }, [isThreadLoading, threadId]);

  useEffect(() => {
    const controller = new AbortController();
    threadAbortRef.current = controller;
    return () => {
      controller.abort();
      probedVisitKeyRef.current = null;
      if (threadAbortRef.current === controller) {
        threadAbortRef.current = null;
      }
    };
  }, [threadId]);

  useEffect(() => {
    const signal = threadAbortRef.current?.signal;
    if (!threadId || !client || !signal || !currentVisitKey) return;
    if (probedVisitKeyRef.current === currentVisitKey || isStreamLoading) {
      return;
    }
    if (localSubmittedRunIdsRef.current.size > 0) {
      probedVisitKeyRef.current = currentVisitKey;
      setResolvedVisitKey(currentVisitKey);
      return;
    }

    const startAttach = () => {
      if (signal.aborted) return;
      probedVisitKeyRef.current = currentVisitKey;
      void attachActiveThreadRun({
        threadId,
        client,
        signal,
        refs: refsRef.current,
        waitForHistory: () =>
          waitForHistoryReady(
            isThreadLoadingRef,
            historyReadyWaitersRef,
            signal
          ),
      }).finally(() => {
        if (!signal.aborted) {
          setResolvedVisitKey(currentVisitKey);
        }
      });
    };

    if (!isThreadSwitchRef.current) {
      startAttach();
      return;
    }
    const timerId = setTimeout(startAttach, THREAD_SWITCH_ATTACH_DEBOUNCE_MS);
    return () => clearTimeout(timerId);
  }, [
    threadId,
    currentVisitKey,
    client,
    isStreamLoading,
    localSubmittedRunIdsRef,
    isThreadSwitchRef,
  ]);

  return Boolean(
    client && currentVisitKey !== null && resolvedVisitKey !== currentVisitKey
  );
};

// Subscribes to thread lifecycle SSE while pending/unnotified jobs exist,
// and attaches on mount to any active server-side run started outside this tab.
export function useBackgroundJobSync<TState extends Record<string, unknown>>(
  args: UseBackgroundJobSyncArgs<TState>
): BackgroundJobSyncResult {
  const {
    threadId,
    client,
    deploymentUrl,
    apiKey,
    backgroundJobs,
    stream,
    session,
    onHistoryRevalidate,
  } = args;

  session.bindStream({
    threadId,
    isLoading: stream.isLoading,
    stop: stream.stop,
    joinStream: stream.joinStream,
  });

  const handledRunsRef = useRef<Set<string>>(new Set());
  const inFlightRunRef = useRef<string | null>(null);
  const prevThreadRef = useRef<string | null>(threadId);
  const visitSeqRef = useRef(0);
  const isThreadSwitchRef = useRef(false);
  const isLoadingRef = useRef(stream.isLoading);
  isLoadingRef.current = stream.isLoading;
  const prevIsLoadingRef = useRef(stream.isLoading);
  const backgroundJobsRef = useRef(backgroundJobs);
  backgroundJobsRef.current = backgroundJobs;
  const joinStreamRef = useRef(session.joinWakeStream);
  joinStreamRef.current = session.joinWakeStream;
  const onWakeRefreshRef = useRef(session.refreshWakeThreadState);
  onWakeRefreshRef.current = session.refreshWakeThreadState;
  const revalidateRef = useRef(onHistoryRevalidate);
  revalidateRef.current = onHistoryRevalidate;
  const catchUpRef = useRef<(() => Promise<void>) | null>(null);

  if (prevThreadRef.current !== threadId) {
    isThreadSwitchRef.current =
      prevThreadRef.current !== null && threadId !== null;
    prevThreadRef.current = threadId;
    visitSeqRef.current += 1;
    handledRunsRef.current = new Set();
    inFlightRunRef.current = null;
  }

  const currentVisitKey = threadId
    ? `${threadId}:${visitSeqRef.current}`
    : null;
  const hasPending = hasPendingJobs(backgroundJobs);
  const { localSubmittedRunIdsRef, clearCreatingThread } = session;
  const wakeSyncRefs: WakeSyncRefs = {
    handledRunsRef,
    inFlightRunRef,
    isLoadingRef,
    backgroundJobsRef,
    localSubmittedRunIdsRef,
    joinStreamRef,
    onWakeRefreshRef,
    revalidateRef,
  };

  const isAttachingActiveRun = useActiveRunAttachment({
    threadId,
    client,
    isStreamLoading: stream.isLoading,
    isThreadLoading: session.managedThread.isLoading,
    currentVisitKey,
    isThreadSwitchRef,
    refs: wakeSyncRefs,
  });

  useEffect(() => {
    if (!threadId || !client || !deploymentUrl || !hasPending) return;

    const controller = new AbortController();
    const wakeSession = createWakeSyncSession({
      threadId,
      client,
      deploymentUrl,
      apiKey,
      signal: controller.signal,
      refs: {
        handledRunsRef,
        inFlightRunRef,
        isLoadingRef,
        backgroundJobsRef,
        localSubmittedRunIdsRef,
        joinStreamRef,
        onWakeRefreshRef,
        revalidateRef,
      },
    });
    catchUpRef.current = wakeSession.catchUpWakeRuns;
    wakeSession.start();

    return () => {
      catchUpRef.current = null;
      controller.abort();
    };
  }, [
    threadId,
    client,
    deploymentUrl,
    apiKey,
    hasPending,
    localSubmittedRunIdsRef,
  ]);

  // Clear creation lock whenever a stream settles (including AbortError paths
  // where the SDK skips onFinish/onError) and run one catch-up if jobs remain.
  useEffect(() => {
    const wasLoading = prevIsLoadingRef.current;
    prevIsLoadingRef.current = stream.isLoading;
    if (!wasLoading || stream.isLoading) return;
    clearCreatingThread();
    if (hasPending) {
      void catchUpRef.current?.().catch(() => undefined);
    }
  }, [stream.isLoading, hasPending, clearCreatingThread]);

  return { isAttachingActiveRun };
}
