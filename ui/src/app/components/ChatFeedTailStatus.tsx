"use client";

import React, { useEffect, useState } from "react";
import { AlertCircle, Loader2, PauseCircle, RotateCcw } from "lucide-react";
import { useToolMessages } from "@/msryzen/i18n/tool-messages";

export type ChatFeedTailStatusProps = {
  isLoading: boolean;
  isStopping: boolean;
  hasPendingApproval: boolean;
  hasActiveRunningTool: boolean;
  isStreamingFinalProse: boolean;
  errorMessage: string | null;
  isLastItemUnfinished: boolean;
  canRetry: boolean;
  canResume: boolean;
  onRetry: () => void;
};

const formatElapsedSeconds = (seconds: number): string => {
  if (seconds < 60) return `${seconds}s`;
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${mins}m ${String(secs).padStart(2, "0")}s`;
};

const useElapsedSeconds = (active: boolean, phaseKey: string): number => {
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    if (!active) {
      setElapsedSec(0);
      return;
    }
    const startedAt = Date.now();
    setElapsedSec(0);
    const timer = window.setInterval(() => {
      setElapsedSec(Math.floor((Date.now() - startedAt) / 1000));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [active, phaseKey]);

  return elapsedSec;
};

type LiveThinkingRowProps = {
  phase: "stopping" | "generating" | "thinking";
};

function LiveThinkingRow({ phase }: LiveThinkingRowProps) {
  const { tt } = useToolMessages();
  const showTimer = phase !== "stopping";
  const elapsedSec = useElapsedSeconds(showTimer, phase);

  let label = tt("tail.thinking");
  if (phase === "stopping") {
    label = tt("tail.stopping");
  } else if (phase === "generating") {
    label = tt("tail.generating");
  }

  return (
    <div
      data-testid="chat-thinking-indicator"
      role="status"
      aria-live="polite"
      className={
        phase === "generating"
          ? "mt-2 flex items-center gap-2 text-xs leading-5"
          : "mt-3 flex items-center gap-2 text-[13.5px] leading-5"
      }
    >
      <Loader2
        className="h-3.5 w-3.5 shrink-0 animate-spin text-muted-foreground motion-reduce:animate-none"
        aria-hidden="true"
      />
      <span
        className={
          phase === "stopping"
            ? "font-medium text-muted-foreground"
            : "thinking-shimmer font-medium"
        }
      >
        {label}
      </span>
      {showTimer && elapsedSec >= 1 && (
        <span className="font-mono text-xs tabular-nums text-fg-subtle">
          {formatElapsedSeconds(elapsedSec)}
        </span>
      )}
    </div>
  );
}

export function ChatFeedTailStatus(props: ChatFeedTailStatusProps) {
  const {
    isLoading,
    isStopping,
    hasPendingApproval,
    hasActiveRunningTool,
    isStreamingFinalProse,
    errorMessage,
    isLastItemUnfinished,
    canRetry,
    canResume,
    onRetry,
  } = props;
  const { tt } = useToolMessages();

  if (hasPendingApproval) return null;

  if (isLoading) {
    if (hasActiveRunningTool && !isStopping) return null;
    let phase: "stopping" | "generating" | "thinking" = "thinking";
    if (isStopping) {
      phase = "stopping";
    } else if (isStreamingFinalProse) {
      phase = "generating";
    }
    return <LiveThinkingRow phase={phase} />;
  }

  if (errorMessage) {
    return (
      <div
        data-testid="chat-inline-error"
        role="alert"
        className="mt-3 flex items-start justify-between gap-3 rounded-xl border border-destructive/30 bg-destructive/5 px-3.5 py-2.5 text-sm"
      >
        <div className="flex min-w-0 items-start gap-2.5">
          <AlertCircle
            className="mt-0.5 h-4 w-4 shrink-0 text-danger"
            aria-hidden="true"
          />
          <div className="min-w-0">
            <p className="text-[13.5px] font-medium leading-5 text-foreground">
              {tt("tail.errorTitle")}
            </p>
            <p className="mt-0.5 break-words text-xs leading-5 text-muted-foreground">
              {errorMessage}
            </p>
          </div>
        </div>
        {canRetry && (
          <button
            type="button"
            onClick={onRetry}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-line bg-card px-2.5 py-1 text-xs font-medium text-foreground transition-colors hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{tt("tail.retry")}</span>
          </button>
        )}
      </div>
    );
  }

  if (isLastItemUnfinished) {
    return (
      <div
        data-testid="chat-unfinished-hint"
        className="mt-3 flex items-center justify-between gap-3 rounded-xl border border-line bg-surface/60 px-3.5 py-2 text-xs text-muted-foreground"
      >
        <div className="flex min-w-0 items-center gap-2">
          <PauseCircle
            className="h-3.5 w-3.5 shrink-0 text-fg-subtle"
            aria-hidden="true"
          />
          <span className="leading-5">{tt("tail.unfinished")}</span>
        </div>
        {canResume && (
          <button
            type="button"
            onClick={onRetry}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-line bg-card px-2.5 py-1 text-xs font-medium text-foreground transition-colors hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <RotateCcw className="h-3 w-3" aria-hidden="true" />
            <span>{tt("tail.resume")}</span>
          </button>
        )}
      </div>
    );
  }

  return null;
}
