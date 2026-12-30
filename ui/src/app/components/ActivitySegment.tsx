"use client";

import React, { useMemo, useState } from "react";
import {
  AlertCircle,
  ChevronRight,
  CircleCheckBigIcon,
  Loader2,
  PauseCircle,
  StopCircle,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { ToolCallBox } from "@/app/components/ToolCallBox";
import {
  type ActivityStep,
  collectRunToolNames,
  isStepActiveRun,
} from "@/app/components/activity-segment";
import {
  type ToolMessageTranslator,
  useToolMessages,
} from "@/msryzen/i18n/tool-messages";
import {
  getToolVerb,
  type LiveRunUpdate,
  type ToolDisplayLocale,
} from "@/msryzen/lib/tool-display";
import type { ActiveToolRun } from "@/msryzen/types";

const MAX_CATEGORIES = 3;

type DerivedStepState = "running" | "awaiting" | "stopped" | "error" | "done";
type SegmentDataState = "running" | "awaiting" | "failed" | "stopped" | "done";

const getStepState = (
  step: ActivityStep,
  isLoading: boolean,
  liveRunUpdates?: ReadonlyMap<string, LiveRunUpdate>
): DerivedStepState => {
  if (step.isAwaitingApproval || step.toolCall.status === "interrupted") {
    return "awaiting";
  }
  if (step.toolCall.status === "error") return "error";
  if (isStepActiveRun(step.toolCall, liveRunUpdates)) return "running";
  if (step.toolCall.status === "pending") {
    return isLoading ? "running" : "stopped";
  }
  return "done";
};

const resolveSegmentState = (states: DerivedStepState[]): SegmentDataState => {
  if (states.some((s) => s === "running")) return "running";
  if (states.some((s) => s === "awaiting")) return "awaiting";
  if (states[states.length - 1] === "error") return "failed";
  if (states.some((s) => s === "stopped")) return "stopped";
  return "done";
};

const buildSummaryText = (
  steps: ActivityStep[],
  locale: ToolDisplayLocale,
  tt: ToolMessageTranslator
): string => {
  const runTools = collectRunToolNames(steps);
  if (runTools.length > 0) {
    const sep = locale === "zh" ? "、" : ", ";
    return tt("activity.stepsRanTools", {
      total: steps.length,
      tools: runTools.join(sep),
    });
  }
  const counts = new Map<string, number>();
  for (const step of steps) {
    const label = getToolVerb(step.toolCall.name, locale);
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  const categories = Array.from(counts.entries());
  const shown = categories
    .slice(0, MAX_CATEGORIES)
    .map(([label, count]) => tt("activity.category", { label, count }));
  if (categories.length > MAX_CATEGORIES) {
    shown.push(
      tt("activity.more", { count: categories.length - MAX_CATEGORIES })
    );
  }
  return shown.join(" · ");
};

function SegmentStatusIcon(props: {
  state: SegmentDataState;
  suppressSpinner?: boolean;
}) {
  const { state, suppressSpinner = false } = props;
  if (state === "running") {
    if (suppressSpinner) {
      return (
        <span
          aria-hidden="true"
          className="inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center"
        >
          <span className="h-1.5 w-1.5 rounded-full bg-fg-subtle" />
        </span>
      );
    }
    return (
      <Loader2
        aria-hidden="true"
        className="h-3.5 w-3.5 shrink-0 animate-spin text-foreground motion-reduce:animate-none"
      />
    );
  }
  if (state === "awaiting") {
    return (
      <PauseCircle
        aria-hidden="true"
        className="h-3.5 w-3.5 shrink-0 text-warning"
      />
    );
  }
  if (state === "failed") {
    return (
      <AlertCircle
        aria-hidden="true"
        className="h-3.5 w-3.5 shrink-0 text-destructive"
      />
    );
  }
  if (state === "stopped") {
    return (
      <StopCircle
        aria-hidden="true"
        className="h-3.5 w-3.5 shrink-0 text-fg-subtle"
      />
    );
  }
  return (
    <CircleCheckBigIcon
      aria-hidden="true"
      className="h-3.5 w-3.5 shrink-0 text-success/75"
    />
  );
}

const getSummaryLabelClass = (state: SegmentDataState): string => {
  if (state === "failed") return "font-medium text-destructive";
  if (state === "awaiting") return "font-medium text-warning";
  if (state === "running") return "font-medium text-foreground";
  return "font-normal text-fg-muted";
};

type ActivitySegmentProps = {
  steps: ActivityStep[];
  isLoading: boolean;
  compactTop?: boolean;
  liveRunUpdates?: ReadonlyMap<string, LiveRunUpdate>;
  activeToolRuns?: Readonly<Record<string, ActiveToolRun>>;
  onFocusApproval?: () => void;
  onPreviewFile?: (path: string, previewHint?: string | null) => void;
  onLocateInLineage?: (runId: string) => void;
};

export function ActivitySegment(props: ActivitySegmentProps) {
  const {
    steps,
    isLoading,
    compactTop = false,
    liveRunUpdates,
    activeToolRuns,
    onFocusApproval,
    onPreviewFile,
    onLocateInLineage,
  } = props;
  const { locale, tt } = useToolMessages();
  const [open, setOpen] = useState(false);

  const summaryText = useMemo(
    () => buildSummaryText(steps, locale, tt),
    [steps, locale, tt]
  );

  const states = steps.map((step) =>
    getStepState(step, isLoading, liveRunUpdates)
  );
  const dataState = resolveSegmentState(states);
  const attentionSteps = steps.filter((_, idx) => {
    const state = states[idx];
    return state === "running" || state === "awaiting" || state === "stopped";
  });
  const visibleSteps = open ? steps : attentionSteps;
  const hasVisibleBody = visibleSteps.length > 0;
  const hasVisibleRunningStep =
    hasVisibleBody &&
    (open
      ? states.some((state) => state === "running")
      : attentionSteps.some((step) => {
          const stepIdx = steps.indexOf(step);
          return states[stepIdx] === "running";
        }));

  return (
    <div
      data-testid="activity-segment"
      data-state={dataState}
      className={cn(
        compactTop ? "mt-1" : "mt-2",
        "w-full min-w-0 max-w-full"
      )}
    >
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
        title={open ? tt("activity.collapse") : tt("activity.expand")}
        className="-mx-1.5 flex w-[calc(100%+0.75rem)] min-w-0 items-center gap-2 rounded-md px-1.5 py-1 text-left text-xs transition-colors duration-150 hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      >
        <SegmentStatusIcon
          state={dataState}
          suppressSpinner={hasVisibleRunningStep}
        />
        <span
          className={cn(
            "min-w-0 flex-1 truncate",
            getSummaryLabelClass(dataState)
          )}
        >
          {summaryText}
        </span>
        <ChevronRight
          aria-hidden="true"
          strokeWidth={1.75}
          className={cn(
            "h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-150 motion-reduce:transition-none",
            open && "rotate-90"
          )}
        />
      </button>

      {hasVisibleBody && (
        <div className="ml-[6px] mt-0.5 min-w-0 space-y-0.5 border-l border-line pl-3 py-0.5">
          {visibleSteps.map((step, idx) => (
            <div key={step.toolCall.id || idx} className="min-w-0">
              <ToolCallBox
                toolCall={step.toolCall}
                isAwaitingApproval={step.isAwaitingApproval}
                onFocusApproval={onFocusApproval}
                onPreviewFile={onPreviewFile}
                onLocateInLineage={onLocateInLineage}
                liveRunUpdates={liveRunUpdates}
                activeToolRun={activeToolRuns?.[step.toolCall.id]}
                isLoading={isLoading}
                flushLeft={false}
                embedded={true}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
