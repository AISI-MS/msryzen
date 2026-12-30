"use client";

import React from "react";
import { useReactFlow, useViewport } from "@xyflow/react";
import {
  ChevronsDownUp,
  ChevronsUpDown,
  Maximize2,
  Minus,
  Plus,
  RotateCcw,
} from "lucide-react";
import { cn } from "@/lib/utils";
import {
  type LineageMessageKey,
  useLineageMessages,
} from "@/msryzen/i18n/lineage-messages";
import { LINEAGE_FIT_VIEW_OPTIONS } from "@/msryzen/lib/lineage-layout";
import type {
  LineageStatusCounts,
  LineageStatusFilter,
} from "@/msryzen/lib/lineage-view";

const FILTER_OPTIONS: Array<{
  value: LineageStatusFilter;
  labelKey: LineageMessageKey;
}> = [
  { value: "all", labelKey: "filter.all" },
  { value: "running", labelKey: "filter.running" },
  { value: "completed", labelKey: "filter.completed" },
  { value: "error", labelKey: "filter.error" },
];

type LineageStatusFilterBarProps = {
  filter: LineageStatusFilter;
  counts: LineageStatusCounts;
  onChange: (next: LineageStatusFilter) => void;
  showKeyPathToggle?: boolean;
  keyPathOnly?: boolean;
  keyPathCount?: number;
  totalRunCount?: number;
  onToggleKeyPath?: () => void;
};

export function LineageStatusFilterBar(props: LineageStatusFilterBarProps) {
  const {
    filter,
    counts,
    onChange,
    showKeyPathToggle = false,
    keyPathOnly = false,
    keyPathCount = 0,
    totalRunCount = 0,
    onToggleKeyPath,
  } = props;
  const { tl } = useLineageMessages();

  return (
    <div
      role="group"
      className="flex flex-wrap items-center gap-1 rounded-lg border border-line bg-card/95 p-1 shadow-sm backdrop-blur-sm"
    >
      {FILTER_OPTIONS.map((option) => {
        const active = filter === option.value;
        const count = counts[option.value];
        return (
          <button
            key={option.value}
            type="button"
            onClick={() => onChange(option.value)}
            className={cn(
              "inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium transition-colors",
              active
                ? "bg-primary text-primary-foreground"
                : "text-muted-foreground hover:bg-accent hover:text-foreground"
            )}
          >
            <span>{tl(option.labelKey)}</span>
            <span
              className={cn(
                "font-mono text-[10px]",
                active ? "opacity-85" : "text-muted-foreground/80"
              )}
            >
              {count}
            </span>
          </button>
        );
      })}
      {showKeyPathToggle && onToggleKeyPath && (
        <>
          <div className="mx-0.5 h-3.5 w-px bg-border" />
          <button
            type="button"
            data-testid="lineage-keypath-toggle"
            aria-pressed={keyPathOnly}
            title={tl("filter.keyPathHint")}
            onClick={onToggleKeyPath}
            className={cn(
              "inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium transition-colors",
              keyPathOnly
                ? "bg-teal-600 text-white dark:bg-teal-500 dark:text-neutral-950"
                : "text-muted-foreground hover:bg-accent hover:text-foreground"
            )}
          >
            <span>{tl("filter.keyPath")}</span>
            <span
              className={cn(
                "font-mono text-[10px]",
                keyPathOnly ? "opacity-90" : "text-muted-foreground/80"
              )}
            >
              {keyPathCount}/{totalRunCount}
            </span>
          </button>
        </>
      )}
    </div>
  );
}

type LineageFloatingToolbarProps = {
  hasBatches: boolean;
  hasCollapsedBatches: boolean;
  onFitView?: () => void;
  onToggleAllBatches: () => void;
  onResetLayout: () => void;
};

export function LineageFloatingToolbar(props: LineageFloatingToolbarProps) {
  const {
    hasBatches,
    hasCollapsedBatches,
    onFitView,
    onToggleAllBatches,
    onResetLayout,
  } = props;
  const { tl } = useLineageMessages();
  const { zoomIn, zoomOut, zoomTo, fitView } = useReactFlow();
  const { zoom } = useViewport();
  const zoomPercent = Math.round(zoom * 100);

  const btnCls =
    "flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground";
  const batchToggleLabel = hasCollapsedBatches
    ? tl("toolbar.expandAllBatches")
    : tl("toolbar.collapseAllBatches");

  return (
    <div className="flex flex-col items-center gap-0.5 rounded-lg border border-line bg-card/95 p-1 shadow-float backdrop-blur-sm">
      <button
        type="button"
        onClick={() => void zoomIn({ duration: 150 })}
        className={btnCls}
        title={tl("toolbar.zoomIn")}
        aria-label={tl("toolbar.zoomIn")}
      >
        <Plus className="h-3.5 w-3.5" />
      </button>
      <button
        type="button"
        onClick={() => void zoomTo(1, { duration: 180 })}
        className="flex h-6 min-w-7 items-center justify-center rounded px-1 font-mono text-[10px] font-medium text-foreground transition-colors hover:bg-accent"
        title={tl("toolbar.zoomReset")}
        aria-label={tl("toolbar.zoomReset")}
      >
        {zoomPercent}%
      </button>
      <button
        type="button"
        onClick={() => void zoomOut({ duration: 150 })}
        className={btnCls}
        title={tl("toolbar.zoomOut")}
        aria-label={tl("toolbar.zoomOut")}
      >
        <Minus className="h-3.5 w-3.5" />
      </button>
      <div className="my-0.5 h-px w-5 bg-border" />
      <button
        type="button"
        onClick={() => {
          if (onFitView) {
            onFitView();
            return;
          }
          void fitView({ ...LINEAGE_FIT_VIEW_OPTIONS, duration: 250 });
        }}
        className={btnCls}
        title={tl("toolbar.fitView")}
        aria-label={tl("toolbar.fitView")}
      >
        <Maximize2 className="h-3.5 w-3.5" />
      </button>
      <button
        type="button"
        onClick={onResetLayout}
        className={btnCls}
        title={tl("toolbar.resetLayout")}
        aria-label={tl("toolbar.resetLayout")}
      >
        <RotateCcw className="h-3.5 w-3.5" />
      </button>
      {hasBatches && (
        <>
          <div className="my-0.5 h-px w-5 bg-border" />
          <button
            type="button"
            onClick={onToggleAllBatches}
            className={btnCls}
            title={batchToggleLabel}
            aria-label={batchToggleLabel}
          >
            {hasCollapsedBatches ? (
              <ChevronsUpDown className="h-3.5 w-3.5" />
            ) : (
              <ChevronsDownUp className="h-3.5 w-3.5" />
            )}
          </button>
        </>
      )}
    </div>
  );
}
