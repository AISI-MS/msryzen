"use client";

import React, { useState, useMemo, useCallback, useEffect } from "react";
import {
  ChevronRight,
  AlertCircle,
  GitBranch,
  Loader2,
  CircleCheckBigIcon,
  PauseCircle,
  StopCircle,
} from "lucide-react";
import { ToolCall } from "@/app/types/types";
import { cn } from "@/lib/utils";
import { LoadExternalComponent } from "@langchain/langgraph-sdk/react-ui";
import {
  type LiveRunUpdate,
  ToolRunSummaryCard,
} from "@/msryzen/components/ToolRunSummaryCard";
import { WebLinkCard } from "@/msryzen/components/WebLinkCard";
import { extractStructuredToolLinks } from "@/msryzen/lib/web-preview";
import { useLocale } from "@/msryzen/i18n";
import { useToolMessages } from "@/msryzen/i18n/tool-messages";
import {
  formatElapsedDuration,
  formatToolSummary,
  getToolFullTooltip,
  getToolVerb,
  shouldHideToolCall,
} from "@/msryzen/lib/tool-display";
import { parseToolRunResult } from "@/msryzen/lib/tool-run-parser";
import type { ActiveToolRun } from "@/msryzen/types";

interface ToolCallBoxProps {
  toolCall: ToolCall;
  uiComponent?: any;
  stream?: any;
  graphId?: string;
  isAwaitingApproval?: boolean;
  onFocusApproval?: () => void;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
  onLocateInLineage?: (runId: string) => void;
  liveRunUpdates?: ReadonlyMap<string, LiveRunUpdate>;
  activeToolRun?: ActiveToolRun;
  isLoading?: boolean;
  flushLeft?: boolean;
  embedded?: boolean;
}

type EffectiveStatus =
  | "running"
  | "completed"
  | "error"
  | "interrupted"
  | "stopped";

const ELAPSED_VISIBLE_AFTER_S = 10;
const OUTPUT_FOLD_THRESHOLD = 12;
const OUTPUT_EDGE_LINES = 5;
const MAX_CACHED_TOOL_TIMESTAMPS = 500;
const TOOL_START_TIMESTAMPS = new Map<string, number>();

const cacheToolStartTimestamp = (key: string, ts: number): void => {
  TOOL_START_TIMESTAMPS.set(key, ts);
  if (TOOL_START_TIMESTAMPS.size > MAX_CACHED_TOOL_TIMESTAMPS) {
    const oldestKey = TOOL_START_TIMESTAMPS.keys().next().value;
    if (oldestKey !== undefined) TOOL_START_TIMESTAMPS.delete(oldestKey);
  }
};

const resolveToolStartTimestamp = (
  toolCallId: string,
  startedAtIso?: string
): number => {
  const parsedIso =
    typeof startedAtIso === "string" && startedAtIso
      ? Date.parse(startedAtIso)
      : Number.NaN;
  if (Number.isFinite(parsedIso)) {
    cacheToolStartTimestamp(toolCallId, parsedIso);
    return parsedIso;
  }
  const cached = TOOL_START_TIMESTAMPS.get(toolCallId);
  if (cached !== undefined) return cached;
  const now = Date.now();
  cacheToolStartTimestamp(toolCallId, now);
  return now;
};

function useElapsedSeconds(
  active: boolean,
  toolCallId: string,
  startedAtIso?: string
): number {
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    if (!active) {
      setSeconds(0);
      return;
    }
    const startedAt = resolveToolStartTimestamp(toolCallId, startedAtIso);
    const tick = () => {
      const elapsed = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
      setSeconds(elapsed);
    };
    tick();
    const timerId = setInterval(tick, 1000);
    return () => clearInterval(timerId);
  }, [active, toolCallId, startedAtIso]);

  return seconds;
}

const formatValue = (value: unknown): string => {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return JSON.stringify(value, null, 2);
};

const focusDefaultApprovalCard = () => {
  const card = document.querySelector<HTMLElement>(
    '[data-testid="hitl-approval-card"]'
  );
  if (!card) return;
  card.scrollIntoView({ behavior: "smooth", block: "center" });
  card.focus();
};

function ToolStatusIcon({ status }: { status: EffectiveStatus }) {
  if (status === "completed") {
    return (
      <CircleCheckBigIcon
        size={14}
        className="h-3.5 w-3.5 shrink-0 text-success"
        aria-hidden="true"
      />
    );
  }
  if (status === "error") {
    return (
      <AlertCircle
        size={14}
        className="h-3.5 w-3.5 shrink-0 text-destructive"
        aria-hidden="true"
      />
    );
  }
  if (status === "running") {
    return (
      <Loader2
        size={14}
        className="h-3.5 w-3.5 shrink-0 animate-spin text-foreground"
        aria-hidden="true"
      />
    );
  }
  if (status === "interrupted") {
    return (
      <PauseCircle
        size={14}
        className="h-3.5 w-3.5 shrink-0 text-warning"
        aria-hidden="true"
      />
    );
  }
  return (
    <StopCircle
      size={14}
      className="h-3.5 w-3.5 shrink-0 text-fg-subtle"
      aria-hidden="true"
    />
  );
}

function CollapsibleOutputBlock({ output }: { output: string }) {
  const { tt } = useToolMessages();
  const [showAll, setShowAll] = useState(false);

  const lines = useMemo(() => output.split(/\r?\n/), [output]);
  const isFolded = !showAll && lines.length > OUTPUT_FOLD_THRESHOLD;
  const hiddenCount = lines.length - 2 * OUTPUT_EDGE_LINES;

  return (
    <div className="min-w-0 overflow-hidden rounded-md border border-line bg-surface-2">
      <div className="max-h-72 overflow-auto p-2.5 font-mono text-xs leading-relaxed text-secondary-foreground">
        {isFolded ? (
          <>
            <pre className="m-0 whitespace-pre-wrap break-words">
              {lines.slice(0, OUTPUT_EDGE_LINES).join("\n")}
            </pre>
            <button
              type="button"
              onClick={() => setShowAll(true)}
              className="my-1 rounded px-1.5 py-0.5 font-sans text-xs text-fg-muted transition-colors hover:bg-hover hover:text-foreground"
            >
              … {tt("row.showMoreLines", { count: hiddenCount })}
            </button>
            <pre className="m-0 whitespace-pre-wrap break-words">
              {lines.slice(-OUTPUT_EDGE_LINES).join("\n")}
            </pre>
          </>
        ) : (
          <>
            <pre className="m-0 whitespace-pre-wrap break-words">{output}</pre>
            {lines.length > OUTPUT_FOLD_THRESHOLD && (
              <button
                type="button"
                onClick={() => setShowAll(false)}
                className="mt-1.5 rounded px-1.5 py-0.5 font-sans text-xs text-fg-muted transition-colors hover:bg-hover hover:text-foreground"
              >
                {tt("row.showLessLines")}
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}

function ToolArgsList({
  name,
  args,
}: {
  name: string;
  args: Record<string, unknown>;
}) {
  const { tt } = useToolMessages();
  const command =
    name === "execute" && typeof args.command === "string"
      ? args.command
      : null;
  const entries = Object.entries(args).filter(
    ([key]) => !(command !== null && key === "command")
  );

  if (command === null && entries.length === 0) {
    return <p className="text-xs text-fg-subtle">{tt("row.noParams")}</p>;
  }

  return (
    <div className="space-y-2">
      {command !== null && (
        <pre className="m-0 overflow-x-auto whitespace-pre-wrap break-words rounded-md border border-line bg-surface-2 px-2.5 py-2 font-mono text-xs leading-relaxed text-foreground">
          <span className="select-none text-fg-subtle" aria-hidden="true">
            ${" "}
          </span>
          {command}
        </pre>
      )}
      {entries.length > 0 && (
        <dl className="space-y-1.5">
          {entries.map(([key, value]) => (
            <div
              key={key}
              className="grid gap-x-3 sm:grid-cols-[minmax(0,9.5rem)_minmax(0,1fr)]"
            >
              <dt className="truncate font-mono text-xs text-fg-subtle">
                {key}
              </dt>
              <dd className="min-w-0 whitespace-pre-wrap break-words font-mono text-xs text-secondary-foreground">
                {formatValue(value)}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

export const ToolCallBox = React.memo<ToolCallBoxProps>(
  ({
    toolCall,
    uiComponent,
    stream,
    graphId,
    isAwaitingApproval = false,
    onFocusApproval,
    onPreviewFile,
    onLocateInLineage,
    liveRunUpdates,
    activeToolRun,
    isLoading = false,
    flushLeft = true,
    embedded = false,
  }) => {
    const { t } = useLocale();
    const { locale, tt } = useToolMessages();
    const [isExpanded, setIsExpanded] = useState(() => Boolean(uiComponent));

    const name = toolCall.name || "";
    const args = useMemo(() => toolCall.args || {}, [toolCall.args]);
    const result = toolCall.result;

    const parsedRunTool = useMemo(
      () =>
        (name === "run_tool" || name === "run_background_command") && result
          ? parseToolRunResult(result)
          : null,
      [name, result]
    );
    const structuredLinks = useMemo(
      () => (!parsedRunTool && result ? extractStructuredToolLinks(result) : []),
      [parsedRunTool, result]
    );

    const effectiveStatus: EffectiveStatus = useMemo(() => {
      if (isAwaitingApproval || toolCall.status === "interrupted") {
        return "interrupted";
      }
      if (toolCall.status === "error") return "error";
      if (toolCall.status === "completed") return "completed";
      return isLoading ? "running" : "stopped";
    }, [isAwaitingApproval, toolCall.status, isLoading]);

    const elapsedSeconds = useElapsedSeconds(
      effectiveStatus === "running",
      toolCall.id,
      activeToolRun?.startedAt
    );

    const toggleExpanded = useCallback(() => {
      setIsExpanded((prev) => !prev);
    }, []);

    if (shouldHideToolCall(name)) {
      return null;
    }

    // Render structured run_tool outputs directly as the primary sleek card to avoid double-card nesting.
    if (parsedRunTool) {
      return (
        <ToolRunSummaryCard
          rawResult={result}
          args={args}
          liveRunUpdates={liveRunUpdates}
          embedded={embedded}
          onPreviewFile={onPreviewFile}
          onLocateInLineage={onLocateInLineage}
        />
      );
    }

    const verb = getToolVerb(name, locale);
    const summary = formatToolSummary(name, args, locale);
    const fullTooltip = getToolFullTooltip(name, args);
    const hasDetails = Boolean(
      uiComponent || result || Object.keys(args).length > 0
    );

    let statusLabel = "";
    if (effectiveStatus === "error") statusLabel = tt("status.error");
    else if (effectiveStatus === "interrupted")
      statusLabel = tt("status.interrupted");
    else if (effectiveStatus === "stopped") statusLabel = tt("status.stopped");

    const showElapsed =
      effectiveStatus === "running" &&
      elapsedSeconds > ELAPSED_VISIBLE_AFTER_S;
    const runningRunId =
      effectiveStatus === "running" &&
      !result &&
      (name === "run_tool" || name === "run_background_command") &&
      activeToolRun?.runId
        ? activeToolRun.runId
        : null;

    return (
      <div className="min-w-0">
        <div className="flex min-w-0 items-center gap-1">
          <button
            type="button"
            onClick={toggleExpanded}
            disabled={!hasDetails}
            aria-expanded={isExpanded}
            aria-label={isExpanded ? tt("row.collapse") : tt("row.expand")}
            title={fullTooltip}
            className={cn(
              "flex min-w-0 flex-1 items-center gap-2 rounded-md py-1 text-left text-xs text-fg-muted transition-colors",
              flushLeft ? "-mx-1.5 px-1.5" : "px-1.5",
              hasDetails
                ? "hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                : "cursor-default"
            )}
          >
            <ToolStatusIcon status={effectiveStatus} />
            <span
              className={cn(
                "shrink-0",
                effectiveStatus === "running" ||
                  effectiveStatus === "error" ||
                  effectiveStatus === "interrupted"
                  ? "font-medium text-foreground"
                  : "font-normal text-fg-muted"
              )}
            >
              {verb}
            </span>
            {summary && (
              <span className="min-w-0 flex-1 truncate font-mono text-xs text-fg-subtle">
                {summary}
              </span>
            )}
            <span className="ml-auto flex shrink-0 items-center gap-2 text-xs text-fg-subtle">
              {showElapsed && (
                <span className="rounded bg-muted px-1.5 py-0.5 tabular-nums text-fg-muted">
                  {tt("status.elapsed", {
                    duration: formatElapsedDuration(elapsedSeconds),
                  })}
                </span>
              )}
              {statusLabel && (
                <span
                  className={cn(
                    effectiveStatus === "error" && "text-destructive",
                    effectiveStatus === "interrupted" && "text-warning"
                  )}
                >
                  {statusLabel}
                </span>
              )}
              {hasDetails && (
                <ChevronRight
                  size={14}
                  strokeWidth={1.75}
                  className={cn(
                    "h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-150 motion-reduce:transition-none",
                    isExpanded && "rotate-90"
                  )}
                  aria-hidden="true"
                />
              )}
            </span>
          </button>

          {runningRunId && onLocateInLineage && (
            <button
              type="button"
              data-testid="running-tool-lineage-btn"
              onClick={(e) => {
                e.stopPropagation();
                onLocateInLineage(runningRunId);
              }}
              title={tt("row.locateLineage")}
              aria-label={tt("row.locateLineage")}
              className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-md px-1.5 py-1 text-xs text-fg-muted transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <GitBranch className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>{tt("row.locateLineageShort")}</span>
            </button>
          )}

          {effectiveStatus === "interrupted" && (
            <button
              type="button"
              onClick={onFocusApproval ?? focusDefaultApprovalCard}
              className="shrink-0 whitespace-nowrap rounded-md px-2 py-1 text-xs font-medium text-warning transition-colors hover:bg-warning-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {tt("row.goToApproval")}
            </button>
          )}
        </div>

        {isExpanded && hasDetails && (
          <div className="mb-2 ml-2 mt-1 min-w-0 space-y-3 border-l border-line-strong pl-4">
            {structuredLinks.length > 0 && (
              <div className="space-y-1.5">
                {structuredLinks.map((item) => (
                  <WebLinkCard
                    key={item.url}
                    item={item}
                    embedded={true}
                    onPreview={onPreviewFile}
                  />
                ))}
              </div>
            )}
            {uiComponent && stream && graphId ? (
              <LoadExternalComponent
                key={uiComponent.id}
                stream={stream}
                message={uiComponent}
                namespace={graphId}
                meta={{
                  status: effectiveStatus,
                  args,
                  result: result ?? t("toolCall.noResult"),
                }}
              />
            ) : (
              <>
                <div>
                  <div className="mb-1 text-xs font-medium text-fg-subtle">
                    {tt("row.params")}
                  </div>
                  <ToolArgsList name={name} args={args} />
                </div>
                {result !== undefined && result !== "" && (
                  <div>
                    <div className="mb-1 text-xs font-medium text-fg-subtle">
                      {tt("row.output")}
                    </div>
                    <CollapsibleOutputBlock
                      output={
                        typeof result === "string"
                          ? result
                          : JSON.stringify(result, null, 2)
                      }
                    />
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </div>
    );
  }
);

ToolCallBox.displayName = "ToolCallBox";
