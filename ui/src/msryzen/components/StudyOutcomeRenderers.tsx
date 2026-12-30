"use client";

import React from "react";
import { Check, Circle, CircleDot, Sparkles, Star, X } from "lucide-react";
import { cn } from "@/lib/utils";
import type { StudyTranslator } from "@/msryzen/i18n/study-messages";
import {
  formatCompactNumber,
  isBaselineTrial,
  isStudyNoImprovement,
  isTrialExecutionFailed,
  isTrialPartialBoolean,
  isTrialRunning,
  isTrialSkipped,
  isWinnerTrial,
} from "@/msryzen/lib/study-view-helpers";
import type {
  StudyObjectiveDirection,
  StudyOutcomeItem,
  StudyOutcomeKind,
  StudyRecord,
  StudyTrial,
} from "@/msryzen/types";

const formatValueWithUnit = (
  value: number,
  unit?: string | null
): string => {
  const num = formatCompactNumber(value);
  if (!unit) return num;
  return unit === "%" ? `${num}%` : `${num} ${unit}`;
};

type DeltaDescriptor = {
  text: string;
  improved: boolean | null;
};

const describeScalarDelta = (
  current: number,
  baseline: number | null | undefined,
  direction?: StudyObjectiveDirection | null,
  unit?: string | null
): DeltaDescriptor | null => {
  if (baseline === null || baseline === undefined) return null;
  const diff = current - baseline;
  if (Math.abs(diff) < 1e-9) {
    return { text: "0", improved: null };
  }
  const arrow = diff > 0 ? "↑" : "↓";
  const absText = formatValueWithUnit(Math.abs(diff), unit);
  let improved: boolean | null = null;
  if (direction === "min") improved = diff < 0;
  else if (direction === "max") improved = diff > 0;
  return { text: `${arrow}${absText}`, improved };
};

const findBaselineTrial = (trials: readonly StudyTrial[]): StudyTrial | null =>
  trials.find((item) => isBaselineTrial(item)) ?? null;

const findHoldoutBaselineTrial = (
  trials: readonly StudyTrial[]
): StudyTrial | null => {
  for (let i = trials.length - 1; i >= 0; i -= 1) {
    const trial = trials[i];
    if (trial.role === "holdout_baseline" && !isTrialExecutionFailed(trial)) {
      return trial;
    }
  }
  return null;
};

const countBooleanProgress = (
  trial: StudyTrial | null,
  study: StudyRecord
): { passed: number; total: number } => {
  const boolOutcomes = (trial?.outcomes ?? []).filter(
    (item) => item.kind === "boolean" || typeof item.passed === "boolean"
  );
  const specCount = study.objective_spec.filter(
    (spec) => spec.kind === "boolean"
  ).length;
  const total = Math.max(boolOutcomes.length, specCount);
  const passed = boolOutcomes.filter((item) => item.passed === true).length;
  return { passed, total };
};

const findBestBooleanTrial = (
  study: StudyRecord,
  bestIds: ReadonlySet<string>
): StudyTrial | null => {
  const eligible = study.trials.filter(
    (trial) => !isTrialExecutionFailed(trial) && !isTrialRunning(trial)
  );
  if (eligible.length === 0) return findBaselineTrial(study.trials);
  const concluded = eligible.filter((trial) => bestIds.has(trial.trial_id));
  const pool = concluded.length > 0 ? concluded : eligible;
  let best = pool[0];
  let bestPassed = countBooleanProgress(best, study).passed;
  for (let i = 1; i < pool.length; i += 1) {
    const candidate = pool[i];
    const passed = countBooleanProgress(candidate, study).passed;
    if (passed >= bestPassed) {
      best = candidate;
      bestPassed = passed;
    }
  }
  return best;
};

const findPrimaryTrial = (study: StudyRecord): StudyTrial | null => {
  if (isStudyNoImprovement(study)) {
    return findBaselineTrial(study.trials);
  }
  const bestIds = new Set(study.conclusion?.best_trial_ids ?? []);
  if (study.outcome_kind === "boolean") {
    return findBestBooleanTrial(study, bestIds);
  }
  const byConclusion = study.trials.find(
    (trial) =>
      bestIds.has(trial.trial_id) &&
      !isTrialSkipped(trial, study.outcome_kind)
  );
  if (byConclusion) return byConclusion;
  const byBadge = study.trials.find(
    (trial) =>
      (trial.badge === "best" || trial.badge === "pareto") &&
      !isTrialSkipped(trial, study.outcome_kind)
  );
  if (byBadge) return byBadge;
  for (let i = study.trials.length - 1; i >= 0; i -= 1) {
    const trial = study.trials[i];
    if (!isTrialSkipped(trial, study.outcome_kind) && !isTrialRunning(trial)) {
      return trial;
    }
  }
  return findBaselineTrial(study.trials);
};

const findPrimaryScalarOutcome = (
  trial: StudyTrial | null,
  study: StudyRecord
): StudyOutcomeItem | null => {
  if (!trial) return null;
  const primaryKey = study.objective_spec.find((s) => s.kind === "scalar")?.key;
  if (primaryKey) {
    const matched = trial.outcomes.find(
      (item) => item.key === primaryKey && typeof item.value === "number"
    );
    if (matched) return matched;
  }
  return (
    trial.outcomes.find(
      (item) => item.kind === "scalar" && typeof item.value === "number"
    ) ?? null
  );
};

const resolveBaselineValueFromTrial = (
  outcome: StudyOutcomeItem,
  baselineTrial: StudyTrial | null
): number | null => {
  const matched = baselineTrial?.outcomes.find(
    (item) => item.key === outcome.key && typeof item.value === "number"
  );
  return typeof matched?.value === "number" ? matched.value : null;
};

// Holdout trials must only compare within the holdout split so train baseline
// metrics never bleed into holdout deltas.
const resolveTrialBaselineValue = (
  trial: StudyTrial,
  outcome: StudyOutcomeItem,
  study: StudyRecord
): number | null => {
  if (isBaselineTrial(trial) || trial.role === "holdout_baseline") {
    return null;
  }
  if (trial.role === "holdout_best") {
    return resolveBaselineValueFromTrial(
      outcome,
      findHoldoutBaselineTrial(study.trials)
    );
  }
  if (typeof outcome.baseline === "number") return outcome.baseline;
  return resolveBaselineValueFromTrial(outcome, findBaselineTrial(study.trials));
};

const resolveDeltaToneClass = (improved: boolean | null): string => {
  if (improved === true) return "text-teal-700 dark:text-teal-400";
  if (improved === false) return "text-danger";
  return "text-fg-muted";
};

const countDiscoveryFindings = (trials: readonly StudyTrial[]): number => {
  let count = 0;
  for (const trial of trials) {
    if (isTrialSkipped(trial, "discovery") || isTrialRunning(trial)) continue;
    const hasNote = Boolean(trial.evidence_note?.trim());
    const hasOutcomeSummary = trial.outcomes.some(
      (item) => Boolean(item.summary?.trim()) || item.passed === true
    );
    if (hasNote || hasOutcomeSummary) count += 1;
  }
  return count;
};

const renderScalarHeaderSummary = (
  study: StudyRecord,
  primaryTrial: StudyTrial | null,
  baselineTrial: StudyTrial | null,
  tStudy: StudyTranslator
) => {
  const outcome = findPrimaryScalarOutcome(primaryTrial, study);
  if (!primaryTrial || !outcome || typeof outcome.value !== "number") {
    return (
      <span className="truncate text-xs text-fg-muted">
        {tStudy("outcome.pending")}
      </span>
    );
  }
  const isSameAsBaseline =
    baselineTrial !== null && primaryTrial.trial_id === baselineTrial.trial_id;
  const baseVal = isSameAsBaseline
    ? null
    : resolveTrialBaselineValue(primaryTrial, outcome, study);
  const valText = formatValueWithUnit(outcome.value, outcome.unit);
  const delta = describeScalarDelta(
    outcome.value,
    baseVal,
    outcome.direction,
    outcome.unit
  );
  const showTransition =
    baseVal !== null && Math.abs(outcome.value - baseVal) >= 1e-9;
  return (
    <span className="inline-flex min-w-0 items-center gap-1 truncate text-xs font-medium text-foreground">
      <span className="truncate text-fg-muted">{outcome.label}</span>
      {showTransition && baseVal !== null ? (
        <span className="font-mono tabular-nums">
          {formatValueWithUnit(baseVal, outcome.unit)} → {valText}
        </span>
      ) : (
        <span className="font-mono tabular-nums">{valText}</span>
      )}
      {delta && (
        <span
          className={cn(
            "font-mono tabular-nums",
            resolveDeltaToneClass(delta.improved)
          )}
        >
          ({delta.text})
        </span>
      )}
    </span>
  );
};

export type StudyHeaderSummaryProps = {
  study: StudyRecord;
  tStudy: StudyTranslator;
};

export function StudyHeaderSummary(props: StudyHeaderSummaryProps) {
  const { study, tStudy } = props;
  const baselineTrial = findBaselineTrial(study.trials);
  const primaryTrial = findPrimaryTrial(study);

  if (study.outcome_kind === "scalar") {
    return renderScalarHeaderSummary(study, primaryTrial, baselineTrial, tStudy);
  }

  if (study.outcome_kind === "multi") {
    if (isStudyNoImprovement(study)) return null;
    const paretoCount = study.trials.filter(
      (trial) =>
        !isTrialSkipped(trial, study.outcome_kind) &&
        (trial.badge === "pareto" || trial.badge === "best")
    ).length;
    return (
      <span className="inline-flex items-center gap-1 truncate text-xs font-medium text-foreground">
        <Star
          className="h-3 w-3 shrink-0 text-teal-600 dark:text-teal-400"
          aria-hidden
        />
        <span className="truncate">
          {paretoCount > 0
            ? tStudy("outcome.multiSummary", { count: paretoCount })
            : tStudy("outcome.multiPending")}
        </span>
      </span>
    );
  }

  if (study.outcome_kind === "boolean") {
    const { passed, total } = countBooleanProgress(primaryTrial, study);
    return (
      <span className="truncate text-xs font-medium text-foreground">
        {total > 0
          ? tStudy("outcome.booleanSummary", { passed, total })
          : tStudy("outcome.pending")}
      </span>
    );
  }

  const findings = countDiscoveryFindings(study.trials);
  return (
    <span className="inline-flex items-center gap-1 truncate text-xs font-medium text-foreground">
      <Sparkles
        className="h-3 w-3 shrink-0 text-teal-600 dark:text-teal-400"
        aria-hidden
      />
      <span className="truncate">
        {findings > 0
          ? tStudy("outcome.discoverySummary", { count: findings })
          : tStudy("outcome.discoveryEmpty")}
      </span>
    </span>
  );
}

const buildTrialTooltip = (
  trial: StudyTrial,
  study: StudyRecord,
  tStudy: StudyTranslator
): string => {
  const parts: string[] = [];
  const label = isBaselineTrial(trial)
    ? tStudy("card.badge.baseline")
    : `#${trial.trial_index}`;
  parts.push(label);
  if (trial.change_summary) parts.push(trial.change_summary);
  if (study.outcome_kind === "discovery" && trial.evidence_note) {
    parts.push(trial.evidence_note);
  } else if (isTrialSkipped(trial, study.outcome_kind)) {
    parts.push(tStudy("card.skippedOutcome"));
  } else if (study.outcome_kind === "boolean") {
    const { passed, total } = countBooleanProgress(trial, study);
    if (total > 0) {
      parts.push(tStudy("outcome.booleanSummary", { passed, total }));
    }
  } else {
    const first = trial.outcomes[0];
    if (first && typeof first.value === "number") {
      parts.push(`${first.label} ${formatValueWithUnit(first.value, first.unit)}`);
    } else if (first?.summary) {
      parts.push(first.summary);
    }
  }
  return parts.join(" · ");
};

const getDotToneClass = (
  trial: StudyTrial,
  outcomeKind: StudyOutcomeKind,
  isWinner: boolean
): string => {
  if (isTrialRunning(trial)) {
    return "border-line-strong bg-surface text-fg-muted";
  }
  if (isTrialSkipped(trial, outcomeKind)) {
    return "border-danger/35 bg-danger-soft text-danger";
  }
  if (isWinner) {
    return "border-teal-600/50 bg-teal-500/12 text-teal-700 dark:border-teal-400/50 dark:text-teal-300";
  }
  if (isBaselineTrial(trial)) {
    return "border-line-strong bg-muted text-foreground";
  }
  return "border-line bg-card text-fg-muted hover:border-line-strong hover:text-foreground";
};

const renderDotIcon = (
  trial: StudyTrial,
  outcomeKind: StudyOutcomeKind,
  isWinner: boolean
) => {
  if (isTrialRunning(trial)) {
    return <CircleDot className="h-2.5 w-2.5 animate-pulse" aria-hidden />;
  }
  if (isTrialSkipped(trial, outcomeKind)) {
    return <X className="h-2.5 w-2.5" aria-hidden />;
  }
  if (isWinner) {
    return <Star className="h-2.5 w-2.5 fill-current" aria-hidden />;
  }
  if (isBaselineTrial(trial)) {
    return <Circle className="h-2 w-2 fill-current" aria-hidden />;
  }
  if (isTrialPartialBoolean(trial, outcomeKind)) {
    return <Circle className="h-2 w-2" aria-hidden />;
  }
  return <Check className="h-2.5 w-2.5" aria-hidden />;
};

export type StudyTrendStripProps = {
  study: StudyRecord;
  tStudy: StudyTranslator;
  onLocateRun?: (runId: string) => void;
};

export function StudyTrendStrip(props: StudyTrendStripProps) {
  const { study, tStudy, onLocateRun } = props;
  if (study.trials.length === 0) return null;
  const bestIds = new Set(study.conclusion?.best_trial_ids ?? []);
  const noImprovement = isStudyNoImprovement(study);

  return (
    <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5 text-[11px]">
      <span className="shrink-0 text-fg-subtle">
        {tStudy("card.trendLabel")}:
      </span>
      <div className="flex items-center gap-1">
        {study.trials.map((trial, idx) => {
          const isWinner = isWinnerTrial(trial, bestIds, noImprovement);
          const runId = trial.run_ids[0];
          const clickable = Boolean(runId && onLocateRun);
          let shortLabel = `#${trial.trial_index}`;
          if (isBaselineTrial(trial)) shortLabel = tStudy("card.badge.baseline");
          else if (isTrialSkipped(trial, study.outcome_kind)) {
            shortLabel = tStudy("card.badge.skipped");
          }

          return (
            <React.Fragment key={trial.trial_id}>
              {idx > 0 && (
                <span className="text-line-strong select-none" aria-hidden>
                  ─
                </span>
              )}
              <button
                type="button"
                disabled={!clickable}
                title={buildTrialTooltip(trial, study, tStudy)}
                onClick={() => {
                  if (runId && onLocateRun) onLocateRun(runId);
                }}
                className={cn(
                  "inline-flex shrink-0 items-center gap-1 rounded-full border px-1.5 py-0.5 font-mono text-[10px] leading-none transition-colors",
                  getDotToneClass(trial, study.outcome_kind, isWinner),
                  clickable ? "cursor-pointer" : "cursor-default"
                )}
              >
                {renderDotIcon(trial, study.outcome_kind, isWinner)}
                <span>{shortLabel}</span>
              </button>
            </React.Fragment>
          );
        })}
      </div>
    </div>
  );
}

const renderScalarOutcome = (trial: StudyTrial, study: StudyRecord) => {
  const outcome = findPrimaryScalarOutcome(trial, study);
  if (!outcome || typeof outcome.value !== "number") return null;
  const baseVal = resolveTrialBaselineValue(trial, outcome, study);
  const delta = describeScalarDelta(
    outcome.value,
    baseVal,
    outcome.direction,
    outcome.unit
  );
  return (
    <span className="inline-flex items-center gap-1 font-mono text-[11px] tabular-nums text-foreground">
      <span className="font-sans text-fg-muted">{outcome.label}</span>
      <span>{formatValueWithUnit(outcome.value, outcome.unit)}</span>
      {delta && (
        <span className={resolveDeltaToneClass(delta.improved)}>
          ({delta.text})
        </span>
      )}
    </span>
  );
};

const renderMultiOutcome = (trial: StudyTrial, study: StudyRecord) => (
  <span className="flex flex-wrap items-center gap-1">
    {trial.outcomes.slice(0, 4).map((item) => {
      if (item.kind === "boolean" || typeof item.passed === "boolean") {
        const ok = item.passed === true;
        return (
          <span
            key={item.key}
            className={cn(
              "inline-flex items-center gap-0.5 rounded bg-muted px-1.5 py-0.5 text-[10px]",
              ok ? "text-teal-700 dark:text-teal-400" : "text-danger"
            )}
          >
            <span>{ok ? "✓" : "✕"}</span>
            <span>{item.label}</span>
          </span>
        );
      }
      if (typeof item.value !== "number") return null;
      const baseVal = resolveTrialBaselineValue(trial, item, study);
      const delta = describeScalarDelta(
        item.value,
        baseVal,
        item.direction,
        item.unit
      );
      let dirArrow = "";
      if (delta && delta.text.startsWith("↑")) dirArrow = " ↑";
      else if (delta && delta.text.startsWith("↓")) dirArrow = " ↓";
      return (
        <span
          key={item.key}
          className="inline-flex items-center gap-1 rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-foreground"
        >
          <span className="font-sans text-fg-muted">{item.label}</span>
          <span>
            {formatValueWithUnit(item.value, item.unit)}
            {dirArrow && (
              <span className={resolveDeltaToneClass(delta?.improved ?? null)}>
                {dirArrow}
              </span>
            )}
          </span>
        </span>
      );
    })}
  </span>
);

const renderBooleanOutcome = (trial: StudyTrial) => (
  <span className="flex flex-wrap items-center gap-1.5 text-[11px]">
    {trial.outcomes.slice(0, 4).map((item) => {
      const ok = item.passed === true;
      return (
        <span
          key={item.key}
          className={cn(
            "inline-flex items-center gap-0.5",
            ok ? "text-teal-700 dark:text-teal-400" : "text-danger"
          )}
        >
          <span>{ok ? "✓" : "✕"}</span>
          <span className="text-foreground">{item.label}</span>
        </span>
      );
    })}
  </span>
);

const renderDiscoveryOutcome = (trial: StudyTrial) => {
  const note =
    trial.evidence_note?.trim() ||
    trial.outcomes.find((item) => item.summary?.trim())?.summary?.trim() ||
    "";
  if (!note) return null;
  return (
    <span className="truncate text-[11px] text-foreground" title={note}>
      {note}
    </span>
  );
};

export type StudyTrialOutcomesProps = {
  study: StudyRecord;
  trial: StudyTrial;
  tStudy: StudyTranslator;
};

export function StudyTrialOutcomes(props: StudyTrialOutcomesProps) {
  const { study, trial, tStudy } = props;
  if (isTrialRunning(trial)) {
    return (
      <span className="text-[11px] text-fg-muted">
        {tStudy("card.runningOutcome")}
      </span>
    );
  }
  if (isTrialSkipped(trial, study.outcome_kind)) {
    const tooltip = trial.constraint_violations.join("; ") || undefined;
    return (
      <span
        className="truncate text-[11px] text-fg-subtle"
        title={tooltip}
      >
        {tStudy("card.skippedOutcome")}
      </span>
    );
  }
  const kind: StudyOutcomeKind = study.outcome_kind;
  if (kind === "scalar") return renderScalarOutcome(trial, study);
  if (kind === "multi") return renderMultiOutcome(trial, study);
  if (kind === "boolean") return renderBooleanOutcome(trial);
  return renderDiscoveryOutcome(trial);
}
