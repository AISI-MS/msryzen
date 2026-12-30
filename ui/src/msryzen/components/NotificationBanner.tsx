"use client";

import React, { useMemo } from "react";
import {
  AlertCircle,
  Bell,
  CheckCircle2,
  GitBranch,
  Square,
} from "lucide-react";
import { cn } from "@/lib/utils";
import {
  type ToolMessageKey,
  useToolMessages,
} from "@/msryzen/i18n/tool-messages";
import {
  extractRunShortLabel,
  formatElapsedDuration,
  parseBackgroundNotification,
} from "@/msryzen/lib/tool-display";

type NotificationBannerProps = {
  status?: string;
  content: string;
  lcData?: Record<string, unknown>;
  onLocateInLineage?: (runId: string) => void;
};

type WakeAppearance = {
  labelKey: ToolMessageKey;
  toneClass: string;
  kind: "success" | "error" | "cancelled" | "default";
};

const resolveWakeAppearance = (
  status: string,
  isBatch: boolean
): WakeAppearance => {
  const normalized = status.toLowerCase();
  if (normalized === "completed" || normalized === "success") {
    return {
      labelKey: isBatch ? "wake.batchCompleted" : "wake.completed",
      toneClass: "text-success",
      kind: "success",
    };
  }
  if (normalized === "error") {
    return {
      labelKey: isBatch ? "wake.batchError" : "wake.error",
      toneClass: "text-danger",
      kind: "error",
    };
  }
  if (normalized === "partial_error") {
    return {
      labelKey: "wake.partialError",
      toneClass: "text-warning",
      kind: "error",
    };
  }
  if (normalized === "cancelled" || normalized === "canceled") {
    return {
      labelKey: "wake.cancelled",
      toneClass: "text-fg-muted",
      kind: "cancelled",
    };
  }
  return {
    labelKey: "wake.default",
    toneClass: "text-foreground",
    kind: "default",
  };
};

const renderWakeIcon = (kind: WakeAppearance["kind"], toneClass: string) => {
  const iconClass = cn("h-3 w-3 shrink-0", toneClass);
  if (kind === "success") {
    return <CheckCircle2 className={iconClass} aria-hidden="true" />;
  }
  if (kind === "error") {
    return <AlertCircle className={iconClass} aria-hidden="true" />;
  }
  if (kind === "cancelled") {
    return <Square className={iconClass} aria-hidden="true" />;
  }
  return <Bell className={iconClass} aria-hidden="true" />;
};

export function NotificationBanner(props: NotificationBannerProps) {
  const { status, content, lcData, onLocateInLineage } = props;
  const { tt } = useToolMessages();

  const parsed = useMemo(
    () => parseBackgroundNotification(lcData, content, status),
    [lcData, content, status]
  );

  const appearance = resolveWakeAppearance(
    parsed.status,
    parsed.kind === "tool_batch"
  );
  const label = tt(appearance.labelKey);
  const runShortLabel = extractRunShortLabel(parsed.runId, parsed.tool);
  const durationText =
    parsed.durationS !== null ? formatElapsedDuration(parsed.durationS) : null;
  const batchSummary =
    parsed.kind === "tool_batch" &&
    parsed.completedCount !== null &&
    parsed.totalCount !== null
      ? tt("wake.batchCount", {
          completed: parsed.completedCount,
          total: parsed.totalCount,
        })
      : null;

  return (
    <div
      role="status"
      data-notification-source="background_job"
      data-testid="wake-divider"
      className="my-2.5 flex w-full items-center gap-2.5 text-[11.5px] text-fg-muted"
    >
      <span className="h-px flex-1 bg-line/70" aria-hidden="true" />
      <div className="flex flex-wrap items-center justify-center gap-1.5 px-1">
        {renderWakeIcon(appearance.kind, appearance.toneClass)}
        <span className={cn("font-medium", appearance.toneClass)}>{label}</span>
        {parsed.tool && (
          <>
            <span className="text-fg-subtle" aria-hidden="true">
              ·
            </span>
            <span className="font-mono text-fg-muted">{parsed.tool}</span>
          </>
        )}
        {runShortLabel && (
          <>
            <span className="text-fg-subtle" aria-hidden="true">
              ·
            </span>
            <span className="font-mono text-fg-subtle">{runShortLabel}</span>
          </>
        )}
        {batchSummary && (
          <>
            <span className="text-fg-subtle" aria-hidden="true">
              ·
            </span>
            <span className="tabular-nums text-fg-subtle">{batchSummary}</span>
          </>
        )}
        {durationText && (
          <>
            <span className="text-fg-subtle" aria-hidden="true">
              ·
            </span>
            <span className="tabular-nums text-fg-subtle">{durationText}</span>
          </>
        )}
        {parsed.runId && onLocateInLineage && (
          <>
            <span className="text-fg-subtle" aria-hidden="true">
              ·
            </span>
            <button
              type="button"
              onClick={() => onLocateInLineage(parsed.runId!)}
              className="inline-flex items-center gap-1 text-fg-muted underline-offset-2 transition-colors hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <GitBranch className="h-3 w-3 shrink-0" aria-hidden="true" />
              <span>{tt("wake.viewLineage")}</span>
            </button>
          </>
        )}
      </div>
      <span className="h-px flex-1 bg-line/70" aria-hidden="true" />
    </div>
  );
}
