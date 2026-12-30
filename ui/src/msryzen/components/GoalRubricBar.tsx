"use client";

import React from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  RefreshCw,
  Target,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useLocale, type MessageKey } from "@/msryzen/i18n";
import type { RubricStatus } from "@/msryzen/types";

const STATUS_BADGE_CLASSES: Record<RubricStatus, string> = {
  active: "bg-muted text-foreground",
  satisfied: "bg-success-soft text-success",
  needs_revision: "bg-warning-soft text-warning",
  max_iterations_reached: "bg-warning-soft text-warning",
  failed: "bg-danger-soft text-danger",
  grader_error: "bg-danger-soft text-danger",
};

const STATUS_LABEL_KEYS: Record<RubricStatus, MessageKey> = {
  active: "goal.status.active",
  satisfied: "goal.status.satisfied",
  needs_revision: "goal.status.needs_revision",
  max_iterations_reached: "goal.status.max_iterations_reached",
  failed: "goal.status.failed",
  grader_error: "goal.status.grader_error",
};

const renderStatusIcon = (status: RubricStatus) => {
  switch (status) {
    case "satisfied":
      return <CheckCircle2 className="h-3 w-3" />;
    case "needs_revision":
      return <RefreshCw className="h-3 w-3" />;
    case "active":
      return <Loader2 className="h-3 w-3 animate-spin" />;
    default:
      return <AlertTriangle className="h-3 w-3" />;
  }
};

export type GoalRubricToggleProps = {
  active: boolean;
  disabled: boolean;
  onToggle: () => void;
};

export function GoalRubricToggle(props: GoalRubricToggleProps) {
  const { active, disabled, onToggle } = props;
  const { t } = useLocale();

  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      disabled={disabled}
      onClick={onToggle}
      aria-pressed={active}
      className={cn(
        "h-8 gap-1.5 rounded-full border px-3 text-xs font-medium shadow-none transition-colors",
        active
          ? "border-foreground/30 bg-selected text-foreground hover:bg-hover"
          : "border-line bg-surface-2/70 text-muted-foreground hover:bg-hover hover:text-foreground"
      )}
    >
      <Target className="h-3.5 w-3.5 shrink-0" />
      <span>{t("goal.toggle")}</span>
    </Button>
  );
}

export type GoalRubricBarProps = {
  activeRubric: string;
  status: RubricStatus | null;
  iterations: number;
  disabled: boolean;
  onClear: () => void;
};

export function GoalRubricBar(props: GoalRubricBarProps) {
  const { activeRubric, status, iterations, disabled, onClear } = props;
  const { t } = useLocale();

  const hasContent = Boolean(activeRubric) || status !== null;
  if (!hasContent) {
    return null;
  }

  return (
    <div
      className="flex items-center justify-between gap-2 border-b border-line bg-surface-2/70 px-4 py-2 text-xs"
      data-testid="goal-rubric-bar"
    >
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <Target className="h-3.5 w-3.5 flex-shrink-0 text-primary" />
        <span className="shrink-0 font-medium text-foreground">
          {t("goal.label")}
        </span>
        {status !== null && (
          <span
            data-testid="goal-rubric-status"
            data-status={status}
            className={cn(
              "inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium",
              STATUS_BADGE_CLASSES[status]
            )}
          >
            {renderStatusIcon(status)}
            <span>{t(STATUS_LABEL_KEYS[status])}</span>
          </span>
        )}
        {iterations > 0 && (
          <span className="shrink-0 text-[11px] text-muted-foreground">
            {t("goal.iteration", { count: iterations })}
          </span>
        )}
        {activeRubric && (
          <span
            className="min-w-0 truncate text-muted-foreground"
            title={activeRubric}
          >
            {activeRubric}
          </span>
        )}
      </div>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        disabled={disabled}
        onClick={onClear}
        aria-label={t("goal.clear")}
        title={t("goal.clear")}
        className="h-6 w-6 flex-shrink-0 text-muted-foreground hover:text-foreground"
      >
        <X className="h-3.5 w-3.5" />
      </Button>
    </div>
  );
}
