"use client";

import React, { useMemo, useState } from "react";
import {
  AlertCircle,
  ChevronDown,
  ChevronRight,
  CircleCheckBigIcon,
  Clock,
  FileText,
  GitBranch,
  Globe,
  Loader2,
  Square,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { type MessageKey, useLocale } from "@/msryzen/i18n";
import { useToolMessages } from "@/msryzen/i18n/tool-messages";
import {
  computeSharedFilenamePrefix,
  formatBytes,
  formatDuration,
  getFileName,
  isHtmlReportDirName,
  middleTruncateFilename,
} from "@/msryzen/lib/file-preview";
import {
  type ToolRunOutputChip,
  type ToolRunSummary,
  parseToolRunResult,
} from "@/msryzen/lib/tool-run-parser";
import {
  extractRunShortLabel,
  type LiveRunUpdate,
} from "@/msryzen/lib/tool-display";

export type { LiveRunUpdate };

type ToolRunSummaryCardProps = {
  rawResult: string | undefined;
  args?: Record<string, unknown>;
  liveRunUpdates?: ReadonlyMap<string, LiveRunUpdate>;
  embedded?: boolean;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
  onLocateInLineage?: (runId: string) => void;
};

const ACTIVE_RUN_STATUSES = new Set(["pending", "queued", "running"]);
const INITIAL_OUTPUT_LIMIT = 8;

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

const STATUS_TEXT_CLASS: Record<string, string> = {
  pending: "text-warning",
  queued: "text-warning",
  running: "text-foreground",
  completed: "text-success",
  success: "text-success",
  error: "text-danger",
  partial_error: "text-warning",
  cancelled: "text-muted-foreground",
};

const renderStatusIcon = (status: string) => {
  if (status === "running") {
    return (
      <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-muted-foreground motion-reduce:animate-none" />
    );
  }
  if (status === "completed" || status === "success") {
    return (
      <CircleCheckBigIcon className="h-3.5 w-3.5 shrink-0 text-success" />
    );
  }
  if (status === "error" || status === "partial_error") {
    return <AlertCircle className="h-3.5 w-3.5 shrink-0 text-danger" />;
  }
  if (status === "cancelled") {
    return <Square className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />;
  }
  return <Clock className="h-3.5 w-3.5 shrink-0 text-warning" />;
};

const isHtmlChip = (chip: ToolRunOutputChip): boolean => {
  const kind = chip.kind.toLowerCase();
  return (
    kind === "html" || kind === "html_report" || isHtmlReportDirName(chip.path)
  );
};

const formatArgValue = (value: unknown): string => {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return JSON.stringify(value, null, 2);
};

const GHOST_ACTION_CLASS =
  "inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs text-fg-muted transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

function ToolRunOutputList(props: {
  outputs: ToolRunOutputChip[];
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
}) {
  const { outputs, onPreviewFile } = props;
  const { t } = useLocale();
  const [showAll, setShowAll] = useState(false);

  const orderedOutputs = useMemo(() => {
    const htmlItems: ToolRunOutputChip[] = [];
    const regularItems: ToolRunOutputChip[] = [];
    for (const chip of outputs) {
      if (isHtmlChip(chip)) {
        htmlItems.push(chip);
      } else {
        regularItems.push(chip);
      }
    }
    return [...htmlItems, ...regularItems];
  }, [outputs]);

  const names = useMemo(
    () => orderedOutputs.map((chip) => getFileName(chip.path)),
    [orderedOutputs]
  );
  const sharedPrefix = useMemo(
    () => computeSharedFilenamePrefix(names),
    [names]
  );

  if (orderedOutputs.length === 0) return null;
  const visible = showAll
    ? orderedOutputs
    : orderedOutputs.slice(0, INITIAL_OUTPUT_LIMIT);
  const hiddenCount = orderedOutputs.length - visible.length;

  return (
    <div
      data-testid="tool-run-outputs-panel"
      className="mt-2.5 border-t border-line pt-2"
    >
      {sharedPrefix && (
        <div className="mb-1 flex items-center gap-1.5 px-2 text-[11px] text-fg-subtle">
          <span className="shrink-0">{t("toolRun.sharedPrefix")}</span>
          <span className="min-w-0 truncate font-mono" title={sharedPrefix}>
            {middleTruncateFilename(sharedPrefix, 44)}
          </span>
        </div>
      )}
      <div className="flex flex-col gap-0.5">
        {visible.map((chip, index) => {
          const html = isHtmlChip(chip);
          const rawName = names[index];
          const displayLabel = sharedPrefix
            ? `…${middleTruncateFilename(rawName.slice(sharedPrefix.length), 42)}`
            : middleTruncateFilename(rawName, 44);
          const sizeText = formatBytes(chip.bytes);

          return (
            <button
              key={chip.path}
              type="button"
              disabled={!onPreviewFile}
              onClick={() =>
                onPreviewFile?.(chip.path, html ? "html" : chip.kind)
              }
              title={chip.path}
              className="flex w-full items-center justify-between gap-3 rounded-md px-2 py-1 text-left transition-colors hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-default disabled:opacity-70"
            >
              <span className="flex min-w-0 items-center gap-2">
                {html ? (
                  <Globe
                    className="h-3.5 w-3.5 shrink-0 text-foreground"
                    aria-hidden="true"
                  />
                ) : (
                  <FileText
                    className="h-3.5 w-3.5 shrink-0 text-muted-foreground"
                    aria-hidden="true"
                  />
                )}
                <span className="min-w-0 truncate font-mono text-xs text-foreground">
                  {displayLabel}
                </span>
              </span>
              {sizeText && (
                <span className="shrink-0 font-mono text-[11px] tabular-nums text-fg-subtle">
                  {sizeText}
                </span>
              )}
            </button>
          );
        })}
      </div>
      {hiddenCount > 0 && (
        <button
          type="button"
          onClick={() => setShowAll(true)}
          className="mt-1 px-2 py-0.5 text-xs text-fg-muted transition-colors hover:text-foreground hover:underline underline-offset-2"
        >
          {t("toolRun.moreOutputs", { count: hiddenCount })}
        </button>
      )}
    </div>
  );
}

function ToolRunArgsPanel(props: { args: Record<string, unknown> }) {
  const entries = Object.entries(props.args);
  if (entries.length === 0) return null;

  return (
    <dl className="mt-2.5 space-y-1.5 border-t border-line pt-2.5">
      {entries.map(([key, value]) => (
        <div
          key={key}
          className="grid gap-x-3 sm:grid-cols-[minmax(0,9rem)_minmax(0,1fr)]"
        >
          <dt className="truncate font-mono text-xs text-fg-subtle">{key}</dt>
          <dd className="min-w-0 whitespace-pre-wrap break-words font-mono text-xs text-secondary-foreground">
            {formatArgValue(value)}
          </dd>
        </div>
      ))}
    </dl>
  );
}

type ToolRunActionBarProps = {
  summary: ToolRunSummary;
  hasOutputs: boolean;
  showOutputs: boolean;
  hasArgs: boolean;
  showArgs: boolean;
  onToggleOutputs: () => void;
  onToggleArgs: () => void;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
  onLocateInLineage?: (runId: string) => void;
};

function ToolRunActionBar(props: ToolRunActionBarProps) {
  const {
    summary,
    hasOutputs,
    showOutputs,
    hasArgs,
    showArgs,
    onToggleOutputs,
    onToggleArgs,
    onPreviewFile,
    onLocateInLineage,
  } = props;
  const { t } = useLocale();
  const { tt } = useToolMessages();

  return (
    <div className="flex flex-wrap items-center gap-0.5">
      {hasOutputs && (
        <button
          type="button"
          data-testid="tool-run-outputs-toggle"
          onClick={onToggleOutputs}
          aria-expanded={showOutputs}
          className={cn(
            GHOST_ACTION_CLASS,
            showOutputs ? "bg-hover text-foreground" : "font-medium text-foreground"
          )}
        >
          <span className="tabular-nums">
            {t("toolRun.outputsCount", { count: summary.outputs.length })}
          </span>
          {showOutputs ? (
            <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.75} />
          ) : (
            <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.75} />
          )}
        </button>
      )}
      {summary.runId && onLocateInLineage && (
        <button
          type="button"
          onClick={() => onLocateInLineage(summary.runId)}
          title={tt("row.locateLineage")}
          aria-label={tt("row.locateLineage")}
          className={GHOST_ACTION_CLASS}
        >
          <GitBranch className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>{tt("row.locateLineageShort")}</span>
        </button>
      )}
      {summary.logPath && onPreviewFile && (
        <button
          type="button"
          onClick={() => onPreviewFile(summary.logPath!, "text")}
          title={tt("row.viewRunLog")}
          aria-label={tt("row.viewRunLog")}
          className={GHOST_ACTION_CLASS}
        >
          <FileText className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>{tt("row.viewRunLogShort")}</span>
        </button>
      )}
      {hasArgs && (
        <button
          type="button"
          onClick={onToggleArgs}
          aria-expanded={showArgs}
          aria-label={showArgs ? tt("row.collapse") : tt("row.expand")}
          className={cn(GHOST_ACTION_CLASS, showArgs && "bg-hover text-foreground")}
        >
          <span>{tt("row.params")}</span>
          {showArgs ? (
            <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.75} />
          ) : (
            <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.75} />
          )}
        </button>
      )}
    </div>
  );
}

const mergeLiveSummary = (
  parsed: ToolRunSummary | null,
  liveRunUpdates?: ReadonlyMap<string, LiveRunUpdate>
): ToolRunSummary | null => {
  if (!parsed) return null;
  const live = parsed.runId ? liveRunUpdates?.get(parsed.runId) : undefined;
  if (!live || !ACTIVE_RUN_STATUSES.has(parsed.status)) return parsed;
  return {
    ...parsed,
    status: live.status,
    durationS: live.durationS ?? parsed.durationS,
    batchSucceeded: live.completedCount ?? parsed.batchSucceeded,
    batchTotal: live.totalCount ?? parsed.batchTotal,
    batchFailed: live.failedCount ?? parsed.batchFailed,
  };
};

function ToolRunIdentity(props: { summary: ToolRunSummary }) {
  const { summary } = props;
  const { t } = useLocale();
  const statusKey = STATUS_LABEL_KEY[summary.status];
  const statusText = statusKey ? t(statusKey) : summary.status;
  const statusClass =
    STATUS_TEXT_CLASS[summary.status] ?? "text-muted-foreground";
  const shortLabel = extractRunShortLabel(summary.runId, summary.tool);

  return (
    <div className="flex min-w-0 flex-wrap items-center gap-1.5">
      {renderStatusIcon(summary.status)}
      <span className="text-[13px] font-medium text-foreground">
        {summary.tool}
      </span>
      {summary.version && (
        <span className="text-xs text-fg-subtle">{summary.version}</span>
      )}
      {shortLabel && (
        <span className="font-mono text-[11.5px] text-fg-subtle">
          {shortLabel}
        </span>
      )}
      <span className={cn("text-xs font-medium", statusClass)}>
        {statusText}
      </span>
      {summary.durationS !== null && (
        <span className="tabular-nums text-fg-subtle">
          · {formatDuration(summary.durationS)}
        </span>
      )}
      {summary.batchTotal !== null && (
        <span className="tabular-nums text-fg-subtle">
          ·{" "}
          {t("toolRun.batchSummary", {
            succeeded: summary.batchSucceeded ?? 0,
            total: summary.batchTotal,
          })}
        </span>
      )}
      {summary.mode === "background" && (
        <span className="text-fg-subtle">· {t("toolRun.background")}</span>
      )}
    </div>
  );
}

export function ToolRunSummaryCard(props: ToolRunSummaryCardProps) {
  const {
    rawResult,
    args,
    liveRunUpdates,
    embedded = false,
    onPreviewFile,
    onLocateInLineage,
  } = props;
  const [showOutputs, setShowOutputs] = useState(false);
  const [showArgs, setShowArgs] = useState(false);

  const parsed = useMemo(() => parseToolRunResult(rawResult), [rawResult]);
  const summary = useMemo(
    () => mergeLiveSummary(parsed, liveRunUpdates),
    [parsed, liveRunUpdates]
  );
  if (!summary) return null;

  const hasOutputs = summary.outputs.length > 0;
  const hasArgs = Boolean(args && Object.keys(args).length > 0);

  return (
    <div
      data-testid="tool-run-summary-card"
      data-embedded={embedded ? "true" : undefined}
      className={cn(
        "text-xs",
        embedded
          ? "rounded-md px-1.5 py-1 transition-colors hover:bg-hover/50"
          : "my-1.5 rounded-xl border border-line bg-card px-3.5 py-2.5"
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
        <ToolRunIdentity summary={summary} />
        <ToolRunActionBar
          summary={summary}
          hasOutputs={hasOutputs}
          showOutputs={showOutputs}
          hasArgs={hasArgs}
          showArgs={showArgs}
          onToggleOutputs={() => setShowOutputs((prev) => !prev)}
          onToggleArgs={() => setShowArgs((prev) => !prev)}
          onPreviewFile={onPreviewFile}
          onLocateInLineage={onLocateInLineage}
        />
      </div>
      {summary.errorMessage && (
        <p className="mt-2 rounded-md bg-danger-soft px-2.5 py-1.5 text-xs text-danger">
          {summary.errorCode ? `[${summary.errorCode}] ` : ""}
          {summary.errorMessage}
        </p>
      )}
      {showOutputs && hasOutputs && (
        <ToolRunOutputList
          outputs={summary.outputs}
          onPreviewFile={onPreviewFile}
        />
      )}
      {showArgs && args && <ToolRunArgsPanel args={args} />}
    </div>
  );
}
