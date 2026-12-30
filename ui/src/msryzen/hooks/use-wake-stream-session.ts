"use client";

import {
  type MutableRefObject,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { Client, ThreadState } from "@langchain/langgraph-sdk";
import type { UseStreamThread } from "@langchain/langgraph-sdk/react";

export type StreamBinding = {
  threadId: string | null;
  isLoading: boolean;
  stop: () => Promise<void>;
  joinStream: (runId: string, lastEventId?: string) => Promise<void>;
};

export type RunCallbackMeta = {
  run_id: string;
  thread_id?: string;
};

export type StopCallbackArgs<TState extends Record<string, unknown>> = {
  mutate: (
    update: Partial<TState> | ((prev: TState) => Partial<TState>)
  ) => void;
};

type UseThreadHistoryStateArgs<TState extends Record<string, unknown>> = {
  client: Client | null | undefined;
  threadId: string | null;
  externalThread?: UseStreamThread<TState>;
  creatingThreadIdRef: MutableRefObject<string | null>;
  onError?: (error: unknown) => void;
};

type ThreadHistorySnapshot<TState extends Record<string, unknown>> = {
  data: ThreadState<TState>[] | undefined;
  error: unknown;
  isLoading: boolean;
};

type UseWakeStreamSessionArgs<TState extends Record<string, unknown>> = {
  client: Client | null | undefined;
  threadId: string | null;
  externalThread?: UseStreamThread<TState>;
  onThreadCreated: (newThreadId: string) => void;
  onHistoryRevalidate?: () => void;
};

export type WakeStreamSession<TState extends Record<string, unknown>> = {
  managedThread: UseStreamThread<TState>;
  localSubmittedRunIdsRef: MutableRefObject<Set<string>>;
  isStoppingStream: boolean;
  handleThreadId: (newThreadId: string) => void;
  handleRunCreated: (run: { run_id: string }) => void;
  handleFinish: (state: ThreadState<TState>, run?: RunCallbackMeta) => void;
  handleError: () => void;
  handleStop: (args: StopCallbackArgs<TState>) => void;
  stopActiveRun: () => void;
  clearCreatingThread: () => void;
  bindStream: (binding: StreamBinding) => void;
  joinWakeStream: (runId: string) => Promise<boolean>;
  refreshWakeThreadState: () => Promise<boolean>;
};

type FinishedValuesSnapshot<TState> = {
  threadId: string | null;
  runId?: string;
  values: TState;
};

type PendingSyncSnapshot<TState> = {
  threadId: string;
  values: TState;
};

// Fetch only the latest checkpoint snapshot; the UI does not expose checkpoint branching.
const HISTORY_LIMIT = 1;
const STOP_CANCEL_WAIT_MS = 5000;

const readSessionReconnectKey = (threadId: string): string | null => {
  if (typeof window === "undefined") return null;
  try {
    return window.sessionStorage.getItem(`lg:stream:${threadId}`);
  } catch {
    return null;
  }
};

const clearSessionReconnectKey = (threadId: string): void => {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(`lg:stream:${threadId}`);
  } catch {
    // Ignore restricted storage environments.
  }
};

const waitMs = (ms: number): Promise<void> =>
  new Promise((resolve) => {
    setTimeout(resolve, ms);
  });

const isActiveHistoryTarget = (
  targetId: string | null,
  activeId: string | null,
  creatingId: string | null
): boolean => {
  if (targetId === activeId) return true;
  return activeId === null && targetId !== null && creatingId === targetId;
};

const buildStopPatch = <TState extends Record<string, unknown>>(
  prev: TState,
  next: TState
): Partial<TState> => {
  const patch: Record<string, unknown> = { ...next };
  if ("__interrupt__" in prev && !("__interrupt__" in next)) {
    patch.__interrupt__ = undefined;
  }
  return patch as Partial<TState>;
};

const consumeFinishedSnapshot = <TState>(
  ref: MutableRefObject<FinishedValuesSnapshot<TState> | null>
): FinishedValuesSnapshot<TState> | null => {
  const current = ref.current;
  ref.current = null;
  return current;
};

const isMatchingFinishedSnapshot = <TState>(
  snapshot: FinishedValuesSnapshot<TState> | null,
  expectedThreadId: string,
  runId: string
): snapshot is FinishedValuesSnapshot<TState> => {
  if (!snapshot || snapshot.threadId !== expectedThreadId) return false;
  return snapshot.runId === undefined || snapshot.runId === runId;
};

// Manages thread state history externally so terminal wake runs can refresh
// checkpoints without relying on useStream's private internal history fetcher.
export function useThreadHistoryState<TState extends Record<string, unknown>>(
  args: UseThreadHistoryStateArgs<TState>
): UseStreamThread<TState> {
  const { client, threadId, externalThread, creatingThreadIdRef, onError } =
    args;
  const [snapshot, setSnapshot] = useState<ThreadHistorySnapshot<TState>>(
    () => ({
      data: undefined,
      error: undefined,
      isLoading: threadId != null,
    })
  );

  const clientRef = useRef(client);
  clientRef.current = client;
  const activeThreadIdRef = useRef(threadId);
  activeThreadIdRef.current = threadId;
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  const requestSeqRef = useRef(0);
  const loadedThreadRef = useRef<string | null>(null);

  const mutate = useCallback(
    async (
      mutateId?: string
    ): Promise<ThreadState<TState>[] | null | undefined> => {
      if (externalThread) return externalThread.mutate(mutateId);
      const targetId = mutateId ?? activeThreadIdRef.current;
      // Reject stale cross-thread calls before bumping sequence or clearing state.
      if (
        !isActiveHistoryTarget(
          targetId,
          activeThreadIdRef.current,
          creatingThreadIdRef.current
        )
      ) {
        return undefined;
      }

      const activeClient = clientRef.current;
      const reqSeq = ++requestSeqRef.current;

      if (!targetId || !activeClient) {
        loadedThreadRef.current = null;
        setSnapshot({ data: undefined, error: undefined, isLoading: false });
        return [];
      }

      setSnapshot((prev) =>
        loadedThreadRef.current === targetId
          ? { ...prev, isLoading: true }
          : { data: undefined, error: undefined, isLoading: true }
      );

      try {
        const states = await activeClient.threads.getHistory<TState>(targetId, {
          limit: HISTORY_LIMIT,
        });
        const stillCurrent =
          reqSeq === requestSeqRef.current &&
          isActiveHistoryTarget(
            targetId,
            activeThreadIdRef.current,
            creatingThreadIdRef.current
          );
        if (!stillCurrent) return undefined;
        loadedThreadRef.current = targetId;
        setSnapshot({ data: states, error: undefined, isLoading: false });
        return states;
      } catch (err) {
        const stillCurrent =
          reqSeq === requestSeqRef.current &&
          isActiveHistoryTarget(
            targetId,
            activeThreadIdRef.current,
            creatingThreadIdRef.current
          );
        if (!stillCurrent) return undefined;
        setSnapshot((prev) => ({ ...prev, error: err, isLoading: false }));
        onErrorRef.current?.(err);
        throw err;
      }
    },
    [externalThread, creatingThreadIdRef]
  );

  useEffect(() => {
    if (externalThread) return;
    if (
      creatingThreadIdRef.current !== null &&
      creatingThreadIdRef.current === threadId
    ) {
      return;
    }
    void mutate(threadId ?? undefined).catch(() => undefined);
  }, [client, threadId, externalThread, creatingThreadIdRef, mutate]);

  const managed = useMemo<UseStreamThread<TState>>(
    () => ({
      data: snapshot.data,
      error: snapshot.error,
      isLoading: snapshot.isLoading,
      mutate,
    }),
    [snapshot.data, snapshot.error, snapshot.isLoading, mutate]
  );

  return externalThread ?? managed;
}

type WakeStreamActionRefs<TState extends Record<string, unknown>> = {
  clientRef: MutableRefObject<Client | null | undefined>;
  threadIdRef: MutableRefObject<string | null>;
  creatingThreadIdRef: MutableRefObject<string | null>;
  activeRunIdRef: MutableRefObject<string | null>;
  pendingSyncValuesRef: MutableRefObject<PendingSyncSnapshot<TState> | null>;
  latestFinishedRef: MutableRefObject<FinishedValuesSnapshot<TState> | null>;
  streamBindingRef: MutableRefObject<StreamBinding | null>;
  runActivityEpochRef: MutableRefObject<number>;
  managedThreadRef: MutableRefObject<UseStreamThread<TState>>;
  onHistoryRevalidateRef: MutableRefObject<(() => void) | undefined>;
  setStoppingThreadId: React.Dispatch<React.SetStateAction<string | null>>;
};

function useWakeStreamActions<TState extends Record<string, unknown>>(
  refs: WakeStreamActionRefs<TState>
) {
  const {
    clientRef,
    threadIdRef,
    creatingThreadIdRef,
    activeRunIdRef,
    pendingSyncValuesRef,
    latestFinishedRef,
    streamBindingRef,
    runActivityEpochRef,
    managedThreadRef,
    onHistoryRevalidateRef,
    setStoppingThreadId,
  } = refs;

  const syncStreamValues = useCallback(
    (
      expectedThreadId: string,
      freshValues: TState | undefined,
      allowCompletedJoin: boolean
    ): boolean => {
      const binding = streamBindingRef.current;
      if (!freshValues || !binding) return false;
      if (
        threadIdRef.current !== expectedThreadId ||
        binding.threadId !== expectedThreadId
      ) {
        return false;
      }
      if (!allowCompletedJoin && binding.isLoading) return false;

      // Clear any stale reconnect key for this exact thread before stop() so
      // the SDK never cancels an active or already-finished run.
      clearSessionReconnectKey(expectedThreadId);
      pendingSyncValuesRef.current = {
        threadId: expectedThreadId,
        values: freshValues,
      };
      try {
        void binding.stop();
      } finally {
        pendingSyncValuesRef.current = null;
      }
      return true;
    },
    [threadIdRef, pendingSyncValuesRef, streamBindingRef]
  );

  const joinWakeStream = useCallback(
    async (runId: string): Promise<boolean> => {
      const expectedThreadId = threadIdRef.current;
      const binding = streamBindingRef.current;
      if (!expectedThreadId || !binding || binding.isLoading) return false;
      if (binding.threadId !== expectedThreadId) return false;

      const startEpoch = runActivityEpochRef.current;
      activeRunIdRef.current = runId;
      latestFinishedRef.current = null;
      // Pass empty lastEventId so SDK omits Last-Event-ID and joins live at the tail.
      await binding.joinStream(runId, "");

      // Sync StreamManager values to the persisted checkpoint after joinStream
      // completes because SDK 1.0.3 joinStream.onSuccess() leaves stale values.
      const finished = consumeFinishedSnapshot(latestFinishedRef);
      if (
        threadIdRef.current !== expectedThreadId ||
        runActivityEpochRef.current !== startEpoch ||
        !isMatchingFinishedSnapshot(finished, expectedThreadId, runId)
      ) {
        return false;
      }
      return syncStreamValues(expectedThreadId, finished.values, true);
    },
    [
      threadIdRef,
      activeRunIdRef,
      streamBindingRef,
      runActivityEpochRef,
      latestFinishedRef,
      syncStreamValues,
    ]
  );

  const refreshWakeThreadState = useCallback(async (): Promise<boolean> => {
    const expectedThreadId = threadIdRef.current;
    if (!expectedThreadId) return false;
    const states = await managedThreadRef.current.mutate(expectedThreadId);
    if (threadIdRef.current !== expectedThreadId) return false;
    const binding = streamBindingRef.current;
    if (!binding || binding.isLoading || binding.threadId !== expectedThreadId) {
      return false;
    }
    const headValues = states?.[0]?.values;
    if (!headValues) return false;
    const synced = syncStreamValues(expectedThreadId, headValues, false);
    if (synced && threadIdRef.current === expectedThreadId) {
      onHistoryRevalidateRef.current?.();
    }
    return synced;
  }, [
    threadIdRef,
    managedThreadRef,
    streamBindingRef,
    onHistoryRevalidateRef,
    syncStreamValues,
  ]);

  // Cancel with wait=true and refresh thread history so stopping a resumed run
  // never leaves branchContext.threadHead stuck on a pre-resume HITL interrupt.
  const stopActiveRun = useCallback(() => {
    const targetThreadId = threadIdRef.current ?? creatingThreadIdRef.current;
    creatingThreadIdRef.current = null;
    const activeRunId =
      (targetThreadId ? readSessionReconnectKey(targetThreadId) : null) ??
      activeRunIdRef.current;
    activeRunIdRef.current = null;
    if (targetThreadId) clearSessionReconnectKey(targetThreadId);

    const binding = streamBindingRef.current;
    if (!targetThreadId) {
      void binding?.stop();
      return;
    }
    setStoppingThreadId(targetThreadId);
    void binding?.stop();

    void (async () => {
      try {
        const activeClient = clientRef.current;
        if (activeRunId && activeClient) {
          await Promise.race([
            activeClient.runs
              .cancel(targetThreadId, activeRunId, true, "interrupt")
              .catch(() => undefined),
            waitMs(STOP_CANCEL_WAIT_MS),
          ]);
        }
        await refreshWakeThreadState();
      } catch {
        // Ignore transient reconcile errors; subsequent thread actions re-fetch state.
      } finally {
        setStoppingThreadId((prev) => (prev === targetThreadId ? null : prev));
      }
    })();
  }, [
    clientRef,
    threadIdRef,
    creatingThreadIdRef,
    activeRunIdRef,
    streamBindingRef,
    setStoppingThreadId,
    refreshWakeThreadState,
  ]);

  return { joinWakeStream, refreshWakeThreadState, stopActiveRun };
}

// Bridges useStream lifecycle callbacks, thread-scoped history state, and
// thread-guarded wake sync so cross-thread switches never corrupt stream values.
export function useWakeStreamSession<TState extends Record<string, unknown>>(
  args: UseWakeStreamSessionArgs<TState>
): WakeStreamSession<TState> {
  const {
    client,
    threadId,
    externalThread,
    onThreadCreated,
    onHistoryRevalidate,
  } = args;

  const clientRef = useRef(client);
  clientRef.current = client;
  const threadIdRef = useRef<string | null>(threadId);
  threadIdRef.current = threadId;
  const prevThreadIdRef = useRef<string | null>(threadId);
  const creatingThreadIdRef = useRef<string | null>(null);
  const activeRunIdRef = useRef<string | null>(null);
  const [stoppingThreadId, setStoppingThreadId] = useState<string | null>(null);
  const localSubmittedRunIdsRef = useRef<Set<string>>(new Set());
  const pendingSyncValuesRef = useRef<PendingSyncSnapshot<TState> | null>(null);
  const latestFinishedRef = useRef<FinishedValuesSnapshot<TState> | null>(null);
  const streamBindingRef = useRef<StreamBinding | null>(null);
  const runActivityEpochRef = useRef(0);
  const onThreadCreatedRef = useRef(onThreadCreated);
  onThreadCreatedRef.current = onThreadCreated;
  const onHistoryRevalidateRef = useRef(onHistoryRevalidate);
  onHistoryRevalidateRef.current = onHistoryRevalidate;

  if (prevThreadIdRef.current !== threadId) {
    const prevThreadId = prevThreadIdRef.current;
    const isEnteringCreatedThread =
      prevThreadId === null &&
      threadId !== null &&
      creatingThreadIdRef.current === threadId;
    prevThreadIdRef.current = threadId;
    if (!isEnteringCreatedThread) {
      creatingThreadIdRef.current = null;
      activeRunIdRef.current = null;
      localSubmittedRunIdsRef.current = new Set();
    }
    pendingSyncValuesRef.current = null;
    latestFinishedRef.current = null;
    runActivityEpochRef.current += 1;
  }

  const clearCreatingThread = useCallback(() => {
    creatingThreadIdRef.current = null;
  }, []);

  const handleThreadId = useCallback((newThreadId: string) => {
    creatingThreadIdRef.current = newThreadId;
    onThreadCreatedRef.current(newThreadId);
  }, []);

  const handleRunCreated = useCallback((run: { run_id: string }) => {
    runActivityEpochRef.current += 1;
    activeRunIdRef.current = run.run_id;
    localSubmittedRunIdsRef.current.add(run.run_id);
    onHistoryRevalidateRef.current?.();
  }, []);

  const handleFinish = useCallback(
    (state: ThreadState<TState>, run?: RunCallbackMeta) => {
      creatingThreadIdRef.current = null;
      activeRunIdRef.current = null;
      latestFinishedRef.current = {
        threadId: run?.thread_id ?? threadIdRef.current,
        runId: run?.run_id,
        values: state.values,
      };
      onHistoryRevalidateRef.current?.();
    },
    []
  );

  const handleError = useCallback(() => {
    creatingThreadIdRef.current = null;
    activeRunIdRef.current = null;
    onHistoryRevalidateRef.current?.();
  }, []);

  const handleStop = useCallback(({ mutate }: StopCallbackArgs<TState>) => {
    const pending = pendingSyncValuesRef.current;
    pendingSyncValuesRef.current = null;
    if (!pending || pending.threadId !== threadIdRef.current) return;
    mutate((prev) => buildStopPatch(prev, pending.values));
  }, []);

  const managedThread = useThreadHistoryState<TState>({
    client,
    threadId,
    externalThread,
    creatingThreadIdRef,
    onError: handleError,
  });
  const managedThreadRef = useRef(managedThread);
  managedThreadRef.current = managedThread;

  const bindStream = useCallback((binding: StreamBinding) => {
    streamBindingRef.current = binding;
  }, []);

  const { joinWakeStream, refreshWakeThreadState, stopActiveRun } =
    useWakeStreamActions({
      clientRef,
      threadIdRef,
      creatingThreadIdRef,
      activeRunIdRef,
      pendingSyncValuesRef,
      latestFinishedRef,
      streamBindingRef,
      runActivityEpochRef,
      managedThreadRef,
      onHistoryRevalidateRef,
      setStoppingThreadId,
    });

  const isStoppingStream =
    stoppingThreadId !== null && stoppingThreadId === threadId;

  return useMemo(
    () => ({
      managedThread,
      localSubmittedRunIdsRef,
      isStoppingStream,
      handleThreadId,
      handleRunCreated,
      handleFinish,
      handleError,
      handleStop,
      stopActiveRun,
      clearCreatingThread,
      bindStream,
      joinWakeStream,
      refreshWakeThreadState,
    }),
    [
      managedThread,
      isStoppingStream,
      handleThreadId,
      handleRunCreated,
      handleFinish,
      handleError,
      handleStop,
      stopActiveRun,
      clearCreatingThread,
      bindStream,
      joinWakeStream,
      refreshWakeThreadState,
    ]
  );
}
