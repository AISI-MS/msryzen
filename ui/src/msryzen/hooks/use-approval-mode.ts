"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { Client } from "@langchain/langgraph-sdk";
import {
  DEFAULT_APPROVAL_MODE,
  isApprovalMode,
  readThreadApprovalMode,
  writeThreadApprovalMode,
} from "@/msryzen/lib/approval";
import type { ApprovalMode } from "@/msryzen/types";

// Persists per-thread approval mode in both localStorage and LangGraph thread metadata.
export function useApprovalMode(
  threadId: string | null,
  client: Client | null | undefined,
  workspaceId: string | null
) {
  const [draftMode, setDraftMode] = useState<ApprovalMode>(
    DEFAULT_APPROVAL_MODE
  );
  const [threadMode, setThreadMode] = useState<ApprovalMode>(() =>
    readThreadApprovalMode(threadId)
  );
  const [isHydrating, setIsHydrating] = useState<boolean>(
    Boolean(threadId && client)
  );

  const draftModeRef = useRef<ApprovalMode>(draftMode);
  draftModeRef.current = draftMode;

  const latestModeRef = useRef<ApprovalMode>(threadId ? threadMode : draftMode);
  latestModeRef.current = threadId ? threadMode : draftMode;

  // Guard against stale async threads.get() responses clobbering a newer local mode change.
  const mutationVersionRef = useRef(0);
  const hydrationPromiseRef = useRef<Promise<ApprovalMode> | null>(null);

  useEffect(() => {
    if (!threadId) {
      setDraftMode(DEFAULT_APPROVAL_MODE);
      latestModeRef.current = DEFAULT_APPROVAL_MODE;
      setIsHydrating(false);
      hydrationPromiseRef.current = null;
      return;
    }

    const cached = readThreadApprovalMode(threadId);
    setThreadMode(cached);
    latestModeRef.current = cached;

    if (!client) {
      setIsHydrating(false);
      hydrationPromiseRef.current = null;
      return;
    }

    let cancelled = false;
    const versionAtStart = mutationVersionRef.current;
    setIsHydrating(true);

    const promise: Promise<ApprovalMode> = client.threads
      .get(threadId)
      .then((thread) => {
        if (cancelled || mutationVersionRef.current !== versionAtStart) {
          return latestModeRef.current;
        }
        const remote = thread.metadata?.approval_mode;
        if (isApprovalMode(remote)) {
          writeThreadApprovalMode(threadId, remote);
          setThreadMode(remote);
          latestModeRef.current = remote;
          return remote;
        }
        return latestModeRef.current;
      })
      .catch(() => latestModeRef.current)
      .finally(() => {
        if (!cancelled) {
          setIsHydrating(false);
          if (hydrationPromiseRef.current === promise) {
            hydrationPromiseRef.current = null;
          }
        }
      });

    hydrationPromiseRef.current = promise;

    return () => {
      cancelled = true;
    };
  }, [threadId, client]);

  // Bind the draft composer mode to a thread newly created by useStream's onThreadId callback.
  const bindNewThread = useCallback((newThreadId: string) => {
    mutationVersionRef.current += 1;
    const mode = draftModeRef.current;
    writeThreadApprovalMode(newThreadId, mode);
    setThreadMode(mode);
    latestModeRef.current = mode;
  }, []);

  const setApprovalMode = useCallback(
    (next: ApprovalMode) => {
      mutationVersionRef.current += 1;
      latestModeRef.current = next;
      if (!threadId) {
        setDraftMode(next);
        return;
      }
      setThreadMode(next);
      writeThreadApprovalMode(threadId, next);
      if (!client) return;
      const metadata: Record<string, string> = { approval_mode: next };
      if (workspaceId) metadata.workspace_id = workspaceId;
      void client.threads.update(threadId, { metadata }).catch((err) => {
        console.error("Failed to persist thread approval_mode:", err);
      });
    },
    [threadId, client, workspaceId]
  );

  // Wait for any in-flight thread metadata hydration so interrupt resume never sends a stale fallback mode.
  const resolveApprovalMode = useCallback(async (): Promise<ApprovalMode> => {
    if (hydrationPromiseRef.current) {
      return hydrationPromiseRef.current;
    }
    return latestModeRef.current;
  }, []);

  const approvalMode = threadId ? threadMode : draftMode;
  return {
    approvalMode,
    setApprovalMode,
    bindNewThread,
    isHydrating,
    resolveApprovalMode,
  };
}
