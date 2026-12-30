"use client";

import React from "react";
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import { Layers, Maximize2, Minimize2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { useLineageMessages } from "@/msryzen/i18n/lineage-messages";
import { useLineageHighlight } from "@/msryzen/components/lineage-highlight-context";
import {
  abbreviateId,
  type BatchCounts,
  TOOL_CATEGORY_DOT_CLASS,
  type ToolCategory,
} from "@/msryzen/lib/lineage-view";

export type LineageBatchNodeData = {
  batchId: string;
  tool: string;
  version: string | null;
  category: ToolCategory;
  counts: BatchCounts;
  onExpand: (batchId: string) => void;
};

export type LineageBatchFlowNode = Node<LineageBatchNodeData, "batch">;

export type LineageBatchGroupNodeData = {
  batchId: string;
  tool: string;
  category: ToolCategory;
  counts: BatchCounts;
  width: number;
  height: number;
  memberIds: string[];
  onCollapse: (batchId: string) => void;
};

export type LineageBatchGroupFlowNode = Node<
  LineageBatchGroupNodeData,
  "batchGroup"
>;

function BatchStatusBar(props: { counts: BatchCounts }) {
  const { counts } = props;
  const total = Math.max(1, counts.total);
  const segments = [
    { key: "completed", count: counts.completed, cls: "bg-success" },
    { key: "running", count: counts.running, cls: "bg-primary" },
    { key: "error", count: counts.error, cls: "bg-danger" },
    { key: "pending", count: counts.pending, cls: "bg-warning" },
    {
      key: "cancelled",
      count: counts.cancelled,
      cls: "bg-muted-foreground/40",
    },
  ].filter((segment) => segment.count > 0);

  return (
    <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-muted">
      {segments.map((segment) => (
        <div
          key={segment.key}
          className={cn("h-full transition-all", segment.cls)}
          style={{ width: `${(segment.count / total) * 100}%` }}
        />
      ))}
    </div>
  );
}

function LineageBatchNodeComponent(props: NodeProps<LineageBatchFlowNode>) {
  const { id, data } = props;
  const { batchId, tool, version, category, counts, onExpand } = data;
  const { highlightedNodeIds, hasHighlight } = useLineageHighlight();
  const highlighted = hasHighlight && highlightedNodeIds.has(id);
  const dimmed = hasHighlight && !highlighted;
  const { tl } = useLineageMessages();

  const summaryParts: Array<{ key: string; text: string; cls: string }> = [];
  if (counts.completed > 0) {
    summaryParts.push({
      key: "completed",
      text: tl("batch.summaryCompleted", { count: counts.completed }),
      cls: "text-success",
    });
  }
  if (counts.running > 0) {
    summaryParts.push({
      key: "running",
      text: tl("batch.summaryRunning", { count: counts.running }),
      cls: "text-primary",
    });
  }
  if (counts.error > 0) {
    summaryParts.push({
      key: "error",
      text: tl("batch.summaryError", { count: counts.error }),
      cls: "text-danger",
    });
  }
  if (counts.pending > 0) {
    summaryParts.push({
      key: "pending",
      text: tl("batch.summaryPending", { count: counts.pending }),
      cls: "text-warning",
    });
  }

  return (
    <div
      data-testid={`lineage-batch-node-${batchId}`}
      className={cn(
        "group relative h-[124px] w-[264px] transition-opacity duration-150",
        dimmed && "opacity-25"
      )}
    >
      {/* Downward-only inset back-cards convey batch multiplicity without blocking edge handles */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-2.5 -bottom-2 top-2 rounded-lg border border-line/70 bg-surface transition-transform duration-150 group-hover:-translate-y-0.5"
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-1.5 -bottom-1 top-1 rounded-lg border border-line/85 bg-card transition-transform duration-150 group-hover:-translate-y-0.5"
      />

      <div
        className={cn(
          "relative flex h-full w-full flex-col justify-between rounded-lg border bg-card px-3 py-2.5 text-card-foreground transition-[transform,border-color,box-shadow] duration-150 group-hover:-translate-y-0.5 group-hover:border-line-strong",
          counts.error > 0 ? "border-danger/60" : "border-line",
          counts.running > 0 && "border-primary/70",
          highlighted &&
            "ring-2 ring-foreground/65 ring-offset-2 ring-offset-background"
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

        <div className="flex items-center justify-between gap-2 border-b border-border/70 pb-1.5">
          <span className="flex min-w-0 items-center gap-1.5 text-[10px] font-medium text-muted-foreground">
            <span
              className={cn(
                "h-2 w-2 shrink-0 rounded-full",
                TOOL_CATEGORY_DOT_CLASS[category]
              )}
            />
            <Layers className="h-3 w-3 shrink-0" />
            <span className="truncate font-mono" title={batchId}>
              {abbreviateId(batchId, 14)}
            </span>
          </span>
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation();
              onExpand(batchId);
            }}
            className="nodrag nopan inline-flex shrink-0 items-center gap-1 rounded border border-line bg-surface px-1.5 py-0.5 text-[10px] font-medium text-foreground transition-colors hover:bg-accent"
          >
            <Maximize2 className="h-2.5 w-2.5" />
            {tl("batch.expand", { count: counts.total })}
          </button>
        </div>

        <div className="flex items-baseline gap-1.5">
          <span className="truncate text-[13px] font-semibold text-foreground">
            {tool}
          </span>
          {version && (
            <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
              {version}
            </span>
          )}
          <span className="ml-auto shrink-0 rounded bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">
            {tl("batch.label")}
          </span>
        </div>

        <div className="space-y-1.5">
          <BatchStatusBar counts={counts} />
          <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-[10px]">
            <div className="flex flex-wrap items-center gap-x-2">
              {summaryParts.map((part) => (
                <span key={part.key} className={cn("font-medium", part.cls)}>
                  {part.text}
                </span>
              ))}
            </div>
            <span className="font-mono text-muted-foreground">
              {tl("batch.summaryTotal", { count: counts.total })}
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}

function LineageBatchGroupNodeComponent(
  props: NodeProps<LineageBatchGroupFlowNode>
) {
  const { data } = props;
  const { batchId, tool, category, counts, width, height, memberIds, onCollapse } =
    data;
  const { highlightedNodeIds, hasHighlight } = useLineageHighlight();
  const anyHighlighted = memberIds.some((memberId) =>
    highlightedNodeIds.has(memberId)
  );
  const dimmed = hasHighlight && !anyHighlighted;
  const { tl } = useLineageMessages();

  return (
    <div
      data-testid={`lineage-batch-group-${batchId}`}
      style={{ width, height }}
      className={cn(
        "pointer-events-none flex flex-col rounded-xl border border-dashed border-line bg-surface/65 transition-opacity duration-150",
        dimmed && "opacity-40"
      )}
    >
      <div className="pointer-events-auto flex items-center justify-between gap-2 rounded-t-xl border-b border-dashed border-line/80 bg-card/70 px-3 py-1.5">
        <div className="flex min-w-0 items-center gap-1.5 text-[11px] font-medium text-foreground">
          <span
            className={cn(
              "h-2 w-2 shrink-0 rounded-full",
              TOOL_CATEGORY_DOT_CLASS[category]
            )}
          />
          <span className="truncate" title={batchId}>
            {tl("batch.groupTitle", { id: abbreviateId(batchId, 12) })}
          </span>
          <span className="truncate text-[10px] text-muted-foreground">
            · {tool} ({counts.total})
          </span>
        </div>
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation();
            onCollapse(batchId);
          }}
          className="nodrag nopan inline-flex shrink-0 items-center gap-1 rounded border border-line bg-card px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          <Minimize2 className="h-2.5 w-2.5" />
          {tl("batch.collapse")}
        </button>
      </div>
    </div>
  );
}

export const LineageBatchNode = React.memo(LineageBatchNodeComponent);
export const LineageBatchGroupNode = React.memo(LineageBatchGroupNodeComponent);
