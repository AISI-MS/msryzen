"use client";

import React from "react";
import {
  AlertCircle,
  ChevronRight,
  CircleCheckBigIcon,
  Loader2,
  StopCircle,
} from "lucide-react";
import type { SubAgent } from "@/app/types/types";
import { cn } from "@/lib/utils";
import { useToolMessages } from "@/msryzen/i18n/tool-messages";
import { formatToolSummary, getToolVerb } from "@/msryzen/lib/tool-display";

interface SubAgentIndicatorProps {
  subAgent: SubAgent;
  onClick: () => void;
  isExpanded?: boolean;
  isLoading?: boolean;
}

const renderSubAgentStatusIcon = (
  status: SubAgent["status"],
  isLoading: boolean
) => {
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
  if (isLoading) {
    return (
      <Loader2
        size={14}
        className="h-3.5 w-3.5 shrink-0 animate-spin text-foreground"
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
};

export const SubAgentIndicator = React.memo<SubAgentIndicatorProps>(
  ({ subAgent, onClick, isExpanded = false, isLoading = false }) => {
    const { locale, tt } = useToolMessages();
    const displayName = subAgent.subAgentName
      ? getToolVerb(subAgent.subAgentName, locale)
      : tt("subAgent.defaultLabel");
    const taskSummary = formatToolSummary("task", subAgent.input ?? {}, locale);

    let statusText = "";
    if (subAgent.status === "error") statusText = tt("subAgent.error");
    else if (subAgent.status === "pending" || subAgent.status === "active") {
      statusText = isLoading
        ? tt("subAgent.running")
        : tt("subAgent.stopped");
    }

    return (
      <button
        type="button"
        onClick={onClick}
        aria-expanded={isExpanded}
        className="flex w-full min-w-0 items-center gap-2 rounded-lg border border-line bg-card px-3 py-2 text-left text-[13.5px] transition-colors hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {renderSubAgentStatusIcon(subAgent.status, isLoading)}
        <span className="shrink-0 font-medium text-foreground">
          {displayName}
        </span>
        {taskSummary && (
          <span className="min-w-0 flex-1 truncate text-xs text-fg-muted">
            {taskSummary}
          </span>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-2 text-xs text-fg-subtle">
          {statusText && (
            <span
              className={cn(
                subAgent.status === "error" && "text-destructive"
              )}
            >
              {statusText}
            </span>
          )}
          <ChevronRight
            size={14}
            className={cn(
              "h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform",
              isExpanded && "rotate-90"
            )}
            aria-hidden="true"
          />
        </span>
      </button>
    );
  }
);

SubAgentIndicator.displayName = "SubAgentIndicator";
