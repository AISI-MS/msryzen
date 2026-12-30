"use client";

import React from "react";
import { Check, Circle, GitBranch, Star, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { StudyTrialOutcomes } from "@/msryzen/components/StudyOutcomeRenderers";
import type { StudyTranslator } from "@/msryzen/i18n/study-messages";
import {
  isBaselineTrial,
  isTrialPartialBoolean,
  isTrialSkipped,
  isWinnerTrial,
} from "@/msryzen/lib/study-view-helpers";
import type { StudyRecord, StudyTrial } from "@/msryzen/types";

export type StudyTrialFilter = "all" | "valid" | "issues";

const renderTrialIcon = (params: {
  skipped: boolean;
  isWinner: boolean;
  baseline: boolean;
  partialBoolean: boolean;
}): React.ReactNode => {
  if (params.skipped) {
    return <X className="h-3 w-3 shrink-0 text-danger" aria-hidden />;
  }
  if (params.isWinner) {
    return (
      <Star
        className="h-3 w-3 shrink-0 fill-current text-teal-600 dark:text-teal-400"
        aria-hidden
      />
    );
  }
  if (params.baseline) {
    return (
      <Circle
        className="h-2.5 w-2.5 shrink-0 fill-current text-fg-muted"
        aria-hidden
      />
    );
  }
  if (params.partialBoolean) {
    return (
      <Circle className="h-2.5 w-2.5 shrink-0 text-fg-muted" aria-hidden />
    );
  }
  return <Check className="h-3 w-3 shrink-0 text-fg-muted" aria-hidden />;
};

const resolveTrialBadgeLabel = (params: {
  trial: StudyTrial;
  skipped: boolean;
  isWinner: boolean;
  baseline: boolean;
  running: boolean;
  tStudy: StudyTranslator;
}): string => {
  const { trial, skipped, isWinner, baseline, running, tStudy } = params;
  if (skipped) return tStudy("card.badge.skipped");
  if (isWinner) {
    if (trial.badge === "pareto") return tStudy("card.badge.pareto");
    return tStudy(running ? "card.badge.best" : "card.badge.bestFinal");
  }
  if (baseline) return tStudy("card.badge.baseline");
  if (trial.badge === "pass") return tStudy("card.badge.pass");
  return "";
};

type TrialExpandedDetailsProps = {
  trial: StudyTrial;
  runId?: string;
  tStudy: StudyTranslator;
  onLocateRun?: (runId: string) => void;
};

function TrialExpandedDetails(props: TrialExpandedDetailsProps) {
  const { trial, runId, tStudy, onLocateRun } = props;
  const hasHypothesis = Boolean(trial.hypothesis.trim());
  const hasEvidence = Boolean(trial.evidence_note?.trim());
  const hasViolations = trial.constraint_violations.length > 0;
  const hasLocate = Boolean(runId && onLocateRun);
  const hasDetails =
    hasHypothesis ||
    hasEvidence ||
    hasViolations ||
    Boolean(trial.param_sig) ||
    hasLocate;

  return (
    <div className="flex flex-col gap-1.5 px-4 pb-2.5 pl-11 text-[11px] text-fg-muted">
      {!hasDetails && (
        <p className="text-fg-subtle">{tStudy("panel.noDetails")}</p>
      )}
      {hasHypothesis && (
        <div>
          <span className="text-fg-subtle">{tStudy("panel.hypothesis")}: </span>
          <span className="text-foreground">{trial.hypothesis}</span>
        </div>
      )}
      {hasEvidence && (
        <div>
          <span className="text-fg-subtle">{tStudy("panel.evidence")}: </span>
          <span className="font-mono text-foreground/90">
            {trial.evidence_note}
          </span>
        </div>
      )}
      {hasViolations && (
        <div className="text-danger">
          <span>{tStudy("panel.violations")}: </span>
          <span>{trial.constraint_violations.join("; ")}</span>
        </div>
      )}
      {trial.param_sig && (
        <div
          className="truncate font-mono text-[10px] text-fg-subtle"
          title={trial.param_sig}
        >
          {tStudy("panel.paramSig")}: {trial.param_sig.slice(0, 23)}
        </div>
      )}
      {hasLocate && runId && onLocateRun && (
        <div className="pt-0.5">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => onLocateRun(runId)}
            className="h-6 gap-1 px-2 text-[11px]"
          >
            <GitBranch className="h-3 w-3" aria-hidden />
            <span>{tStudy("panel.locateLineage")}</span>
          </Button>
        </div>
      )}
    </div>
  );
}

type TrialRowItemProps = {
  study: StudyRecord;
  trial: StudyTrial;
  expanded: boolean;
  isWinner: boolean;
  running: boolean;
  tStudy: StudyTranslator;
  onToggle: () => void;
  onLocateRun?: (runId: string) => void;
};

function TrialRowItem(props: TrialRowItemProps) {
  const {
    study,
    trial,
    expanded,
    isWinner,
    running,
    tStudy,
    onToggle,
    onLocateRun,
  } = props;
  const skipped = isTrialSkipped(trial, study.outcome_kind);
  const baseline = isBaselineTrial(trial);
  const partialBoolean = isTrialPartialBoolean(trial, study.outcome_kind);
  const runId = trial.run_ids[0];
  const fallbackChange = baseline
    ? tStudy("card.baselineChange")
    : `#${trial.trial_index}`;
  const changeLabel = trial.change_summary.trim() || fallbackChange;
  const badgeLabel = resolveTrialBadgeLabel({
    trial,
    skipped,
    isWinner,
    baseline,
    running,
    tStudy,
  });

  return (
    <div
      data-testid={`study-trial-row-${trial.trial_id}`}
      className={cn(
        "border-b border-line/60 last:border-b-0",
        expanded && "bg-surface/70"
      )}
    >
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        className={cn(
          "flex w-full items-center gap-2 px-4 py-2 text-left text-xs transition-colors hover:bg-hover/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
          skipped && "opacity-75"
        )}
      >
        {renderTrialIcon({ skipped, isWinner, baseline, partialBoolean })}
        <span className="w-7 shrink-0 font-mono text-[11px] tabular-nums text-fg-subtle">
          #{trial.trial_index}
        </span>
        <span
          className="min-w-0 flex-1 truncate text-foreground"
          title={changeLabel}
        >
          {changeLabel}
        </span>
        <div className="flex max-w-[46%] min-w-0 shrink-0 items-center justify-end gap-1.5">
          <StudyTrialOutcomes study={study} trial={trial} tStudy={tStudy} />
          {badgeLabel && (
            <span
              className={cn(
                "shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-medium",
                isWinner
                  ? "bg-teal-500/12 text-teal-700 dark:text-teal-300"
                  : "bg-muted text-fg-muted"
              )}
            >
              {badgeLabel}
            </span>
          )}
        </div>
      </button>

      {expanded && (
        <TrialExpandedDetails
          trial={trial}
          runId={runId}
          tStudy={tStudy}
          onLocateRun={onLocateRun}
        />
      )}
    </div>
  );
}

export type StudyTrialListProps = {
  study: StudyRecord;
  filteredTrials: readonly StudyTrial[];
  issueCount: number;
  filter: StudyTrialFilter;
  selectedTrialId: string | null;
  bestIds: ReadonlySet<string>;
  noImprovement: boolean;
  running: boolean;
  tStudy: StudyTranslator;
  onChangeFilter: (next: StudyTrialFilter) => void;
  onToggleTrial: (trialId: string) => void;
  onLocateRun?: (runId: string) => void;
};

export function StudyTrialList(props: StudyTrialListProps) {
  const {
    study,
    filteredTrials,
    issueCount,
    filter,
    selectedTrialId,
    bestIds,
    noImprovement,
    running,
    tStudy,
    onChangeFilter,
    onToggleTrial,
    onLocateRun,
  } = props;
  const filterOptions: ReadonlyArray<readonly [StudyTrialFilter, string]> = [
    ["all", tStudy("panel.filterAll")],
    ["valid", tStudy("panel.filterValid")],
    ["issues", `${tStudy("panel.filterIssues")} (${issueCount})`],
  ];

  return (
    <div className="flex flex-col">
      <div className="flex items-center justify-between gap-2 border-b border-line/70 px-4 py-2 text-[11px] text-fg-subtle">
        <span>
          {tStudy("card.trialsHeaderConcluded", {
            count: study.trials.length,
          })}
        </span>
        {issueCount > 0 && (
          <div className="flex shrink-0 items-center gap-1">
            {filterOptions.map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => onChangeFilter(key)}
                className={cn(
                  "rounded-full px-2 py-0.5 text-[10px] font-medium transition-colors",
                  filter === key
                    ? "bg-foreground text-background"
                    : "text-fg-muted hover:bg-hover hover:text-foreground"
                )}
              >
                {label}
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="flex flex-col">
        {filteredTrials.map((trial) => (
          <TrialRowItem
            key={trial.trial_id}
            study={study}
            trial={trial}
            expanded={selectedTrialId === trial.trial_id}
            isWinner={isWinnerTrial(trial, bestIds, noImprovement)}
            running={running}
            tStudy={tStudy}
            onToggle={() => onToggleTrial(trial.trial_id)}
            onLocateRun={onLocateRun}
          />
        ))}
      </div>
    </div>
  );
}
