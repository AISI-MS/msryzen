"use client";

import React from "react";
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Clock,
  FileText,
  Loader2,
  Square,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { type MessageKey, useLocale } from "@/msryzen/i18n";
import {
  type LineageMessageKey,
  useLineageMessages,
} from "@/msryzen/i18n/lineage-messages";
import { useLineageHighlight } from "@/msryzen/components/lineage-highlight-context";
import { formatDuration, middleTruncateFilename } from "@/msryzen/lib/file-preview";
import {
  getErrorFirstLine,
  getFirstInputSummary,
  type NormalizedRunStatus,
  TOOL_CATEGORY_DOT_CLASS,
  type ToolCategory,
} from "@/msryzen/lib/lineage-view";
import type { RunNode, RunNodeBadge, RunNodeBadgeTone } from "@/msryzen/types";

export type LineageRunNodeData = {
  run: RunNode;
  category: ToolCategory;
  normalizedStatus: NormalizedRunStatus;
};

export type LineageRunFlowNode = Node<LineageRunNodeData, "run">;

const CATEGORY_LABEL_KEY: Record<ToolCategory, LineageMessageKey> = {
  convert: "category.convert",
  deconv: "category.deconv",
  search: "category.search",
  quant: "category.quant",
  analysis: "category.analysis",
  tool: "category.tool",
  custom: "category.custom",
};

const STATUS_LABEL_KEY: Record<string, MessageKey> = {
  pending: "toolRun.status.pending",
  queued: "toolRun.status.queued",
  running: "toolRun.status.running",
  completed: "toolRun.status.completed",
  success: "toolRun.status.success",
  error: "toolRun.status.error",
  partial_error: "toolRun.status.partial_error",
  cancelled: "toolRun.status.cancelled",
};

const CARD_STATUS_CLASS: Record<NormalizedRunStatus, string> = {
  pending: "border-dashed border-warning/60",
  running: "border-primary/70",
  completed: "border-success/55",
  error: "border-danger/70",
  cancelled: "border-line",
};

const PILL_STATUS_CLASS: Record<NormalizedRunStatus, string> = {
  pending: "bg-warning-soft text-warning",
  running: "bg-primary/15 text-primary",
  completed: "bg-success-soft text-success",
  error: "bg-danger-soft text-danger",
  cancelled: "bg-muted text-muted-foreground",
};

const renderStatusIcon = (status: NormalizedRunStatus) => {
  if (status === "running") {
    return <Loader2 className="h-3 w-3 shrink-0 animate-spin" />;
  }
  if (status === "completed") {
    return <CheckCircle2 className="h-3 w-3 shrink-0" />;
  }
  if (status === "error") {
    return <AlertCircle className="h-3 w-3 shrink-0" />;
  }
  if (status === "cancelled") {
    return <Square className="h-2.5 w-2.5 shrink-0" />;
  }
  return <Clock className="h-3 w-3 shrink-0" />;
};

const formatErrorBanner = (run: RunNode): string | null => {
  const firstLine = getErrorFirstLine(run.error_message);
  if (firstLine && run.error_code) return `${run.error_code}: ${firstLine}`;
  if (firstLine) return firstLine;
  return run.error_code ?? null;
};

function RunNodeMetaRow(props: { run: RunNode }) {
  const { run } = props;
  const { tl } = useLineageMessages();
  const durationText = formatDuration(run.duration_s ?? run.elapsed_s);
  const inputSummary = getFirstInputSummary(run);
  const outputCount = run.outputs?.length ?? 0;
  const outputLabel =
    outputCount === 1
      ? tl("node.outputCountSingle")
      : tl("node.outputCount", { count: outputCount });

  const displayInputName = inputSummary
    ? middleTruncateFilename(
        inputSummary.firstName,
        inputSummary.extraCount > 0 ? 18 : 21
      )
    : null;

  return (
    <div className="flex items-center justify-between gap-2 text-[10px] text-muted-foreground">
      {inputSummary && displayInputName ? (
        <span
          className="flex min-w-0 flex-1 items-center gap-1"
          title={inputSummary.fullPath}
        >
          <span className="inline-flex min-w-0 max-w-full items-center gap-1 rounded border border-line bg-surface px-1.5 py-0.5 text-foreground/90">
            <FileText className="h-2.5 w-2.5 shrink-0 text-muted-foreground" />
            <span className="truncate">{displayInputName}</span>
          </span>
          {inputSummary.extraCount > 0 && (
            <span className="shrink-0 font-mono text-[10px]">
              +{inputSummary.extraCount}
            </span>
          )}
        </span>
      ) : (
        <span className="truncate text-[10px] text-muted-foreground/80">
          {tl("node.upstreamInput")}
        </span>
      )}
      <span className="flex shrink-0 items-center gap-1 font-mono text-[10px]">
        <span>{durationText}</span>
        {outputCount > 0 && (
          <>
            <span>·</span>
            <span className="font-sans">{outputLabel}</span>
          </>
        )}
      </span>
    </div>
  );
}

function RunNodeErrorStrip(props: {
  run: RunNode;
  normalizedStatus: NormalizedRunStatus;
}) {
  const { run, normalizedStatus } = props;
  if (normalizedStatus !== "error") return null;
  const errorText = formatErrorBanner(run);
  if (!errorText) return null;

  return (
    <div
      className="flex items-center gap-1 rounded bg-danger-soft px-1.5 py-0.5 text-[10px] leading-tight text-danger"
      title={run.error_message ?? errorText}
    >
      <AlertTriangle className="h-2.5 w-2.5 shrink-0" />
      <span className="truncate">{errorText}</span>
    </div>
  );
}

const OVERLAY_BADGE_CLASS: Record<RunNodeBadgeTone, string> = {
  accent:
    "border border-teal-600/35 bg-teal-500/10 text-teal-700 dark:border-teal-400/40 dark:text-teal-300",
  neutral: "border border-line bg-surface text-foreground/85",
  muted: "bg-muted text-muted-foreground",
  danger: "bg-danger-soft text-danger",
};

function RunNodeTitleRow(props: {
  run: RunNode;
  overlayBadge?: RunNodeBadge;
}) {
  const { run, overlayBadge } = props;
  const { tl } = useLineageMessages();
  return (
    <div className="flex items-center justify-between gap-1.5 pt-0.5">
      <div className="flex min-w-0 items-baseline gap-1.5">
        <span
          className="truncate text-[13px] font-semibold leading-tight text-foreground"
          title={run.tool}
        >
          {run.tool}
        </span>
        {run.version && (
          <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
            {run.version}
          </span>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        {overlayBadge && (
          <span
            data-testid="lineage-node-badge"
            title={overlayBadge.title ?? overlayBadge.label}
            className={cn(
              "max-w-[92px] truncate rounded px-1.5 py-0.5 font-mono text-[10px] font-medium leading-none",
              OVERLAY_BADGE_CLASS[overlayBadge.tone]
            )}
          >
            {overlayBadge.label}
          </span>
        )}
        {run.mode === "background" && (
          <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[9px] font-medium text-muted-foreground">
            {tl("node.backgroundBadge")}
          </span>
        )}
      </div>
    </div>
  );
}

const resolveOverlayNodeTone = (
  id: string,
  highlight: ReturnType<typeof useLineageHighlight>
): "emphasized" | "dimmed" | "none" => {
  if (highlight.hasHighlight || !highlight.hasOverlayHighlight) return "none";
  if (highlight.emphasizedNodeIds.has(id)) return "emphasized";
  if (highlight.dimmedNodeIds.has(id)) return "dimmed";
  return "none";
};

function LineageRunNodeComponent(props: NodeProps<LineageRunFlowNode>) {
  const { id, data } = props;
  const { run, category, normalizedStatus } = data;
  const highlight = useLineageHighlight();
  const selected = id === highlight.selectedId;
  const highlighted =
    highlight.hasHighlight && highlight.highlightedNodeIds.has(id);
  const dimmed = highlight.hasHighlight && !highlighted;
  const overlayTone = resolveOverlayNodeTone(id, highlight);
  const overlayBadge = highlight.nodeBadges.get(run.run_id);
  const { t } = useLocale();
  const { tl } = useLineageMessages();

  const statusKey = STATUS_LABEL_KEY[run.status];
  const statusText = statusKey ? t(statusKey) : run.status;

  return (
    <div
      data-testid={`lineage-run-node-${run.run_id}`}
      data-highlight-state={overlayTone === "none" ? undefined : overlayTone}
      className={cn(
        "group relative h-[112px] w-[264px]",
        dimmed && "opacity-25",
        overlayTone === "dimmed" && "opacity-55"
      )}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!pointer-events-none !h-1 !w-1 !border-0 !bg-transparent !opacity-0"
      />
      <Handle
        type="source"
        position={Position.Right}
        className="!pointer-events-none !h-1 !w-1 !border-0 !bg-transparent !opacity-0"
      />
      <div
        className={cn(
          "relative flex h-full w-full flex-col justify-between rounded-lg border bg-card px-2.5 py-2 text-card-foreground transition-[transform,box-shadow,border-color] duration-150 group-hover:-translate-y-0.5 group-hover:border-line-strong",
          CARD_STATUS_CLASS[normalizedStatus],
          overlayTone === "emphasized" &&
            !selected &&
            "border-teal-600/60 ring-1 ring-teal-600/70 dark:border-teal-400/60 dark:ring-teal-400/70",
          highlighted && !selected && "ring-1 ring-foreground/30 shadow-sm",
          selected &&
            "ring-2 ring-foreground/80 ring-offset-2 ring-offset-background"
        )}
      >

      <div className="flex items-center justify-between gap-1.5 border-b border-border/70 pb-1">
        <span className="flex min-w-0 items-center gap-1.5 text-[10px] font-medium text-muted-foreground">
          <span
            className={cn(
              "h-2 w-2 shrink-0 rounded-full",
              TOOL_CATEGORY_DOT_CLASS[category]
            )}
          />
          <span className="truncate">{tl(CATEGORY_LABEL_KEY[category])}</span>
        </span>
        <span
          className={cn(
            "inline-flex shrink-0 items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px] font-medium leading-none",
            PILL_STATUS_CLASS[normalizedStatus]
          )}
        >
          {renderStatusIcon(normalizedStatus)}
          <span>{statusText}</span>
        </span>
      </div>

      <RunNodeTitleRow run={run} overlayBadge={overlayBadge} />

      <RunNodeMetaRow run={run} />
      <RunNodeErrorStrip run={run} normalizedStatus={normalizedStatus} />
      </div>
    </div>
  );
}

export const LineageRunNode = React.memo(LineageRunNodeComponent);
