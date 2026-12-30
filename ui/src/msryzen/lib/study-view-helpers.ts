import type {
  StudyMessageKey,
  StudyTranslator,
} from "@/msryzen/i18n/study-messages";
import type {
  ParamPriorSpec,
  StudyOutcomeKind,
  StudyRecord,
  StudyTrial,
} from "@/msryzen/types";

const FAILED_STATUSES = new Set([
  "failed",
  "error",
  "skipped",
  "timeout",
  "cancelled",
]);

const RUNNING_STATUSES = new Set(["running", "pending", "queued"]);

const MAX_COLLAPSED_ROWS = 4;

export const isTrialExecutionFailed = (trial: StudyTrial): boolean =>
  !trial.constraints_ok || FAILED_STATUSES.has(trial.status);

export const isTrialRunning = (trial: StudyTrial): boolean =>
  RUNNING_STATUSES.has(trial.status);

// Boolean trials with badge="fail" can still be valid partial-pass runs when
// constraints held and execution completed normally.
export const isTrialPartialBoolean = (
  trial: StudyTrial,
  outcomeKind: StudyOutcomeKind
): boolean =>
  outcomeKind === "boolean" &&
  !isTrialExecutionFailed(trial) &&
  !isTrialRunning(trial) &&
  trial.badge === "fail";

export const isTrialSkipped = (
  trial: StudyTrial,
  outcomeKind?: StudyOutcomeKind
): boolean =>
  isTrialExecutionFailed(trial) ||
  (outcomeKind !== "boolean" && trial.badge === "fail");

export const isStudyNoImprovement = (study: StudyRecord): boolean =>
  study.conclusion?.validation_mode === "no_improvement";

export const isBaselineTrial = (trial: StudyTrial): boolean =>
  trial.role === "baseline" || trial.badge === "baseline";

export const isWinnerTrial = (
  trial: StudyTrial,
  bestIds: ReadonlySet<string>,
  noImprovement = false
): boolean => {
  if (noImprovement || isTrialExecutionFailed(trial) || trial.badge === "fail") {
    return false;
  }
  return (
    bestIds.has(trial.trial_id) ||
    trial.badge === "best" ||
    trial.badge === "pareto"
  );
};

export const formatCompactNumber = (value: number): string => {
  if (!Number.isFinite(value)) return "—";
  if (Number.isInteger(value)) return String(value);
  const abs = Math.abs(value);
  const digits = abs >= 100 ? 1 : 2;
  return Number(value.toFixed(digits)).toString();
};

const formatInvariantValue = (value: unknown): string => {
  if (typeof value === "string" || typeof value === "number") {
    return String(value);
  }
  if (typeof value === "boolean") return value ? "true" : "false";
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
};

export const collectConstraintLines = (
  study: StudyRecord,
  tStudy: StudyTranslator
): string[] => {
  const lines: string[] = [];
  for (const [key, value] of Object.entries(study.invariants.locked_params)) {
    lines.push(`${key} = ${formatInvariantValue(value)}`);
  }
  if (
    study.invariants.max_duration_s !== null &&
    study.invariants.max_duration_s > 0
  ) {
    lines.push(
      tStudy("card.constraintDuration", {
        seconds: study.invariants.max_duration_s,
      })
    );
  }
  const inputCount = Object.keys(study.invariants.input_fingerprints).length;
  if (inputCount > 0) {
    lines.push(tStudy("card.constraintInputs", { count: inputCount }));
  }
  return lines;
};

const compareKeyTrials = (
  a: StudyTrial,
  b: StudyTrial,
  bestIds: ReadonlySet<string>,
  noImprovement: boolean
): number => {
  const aBase = isBaselineTrial(a);
  const bBase = isBaselineTrial(b);
  if (aBase !== bBase) return aBase ? 1 : -1;
  const aWin = isWinnerTrial(a, bestIds, noImprovement);
  const bWin = isWinnerTrial(b, bestIds, noImprovement);
  if (aWin !== bWin) return aWin ? -1 : 1;
  return b.trial_index - a.trial_index;
};

// Selects up to 4 representative trials (best/pareto + latest 2 + baseline)
// so the live card stays compact without flooding the chat header.
export const selectKeyTrials = (study: StudyRecord): StudyTrial[] => {
  const { trials } = study;
  const bestIds = new Set(study.conclusion?.best_trial_ids ?? []);
  const noImprovement = isStudyNoImprovement(study);
  if (trials.length <= MAX_COLLAPSED_ROWS) {
    return [...trials].sort((a, b) =>
      compareKeyTrials(a, b, bestIds, noImprovement)
    );
  }

  const picked = new Map<string, StudyTrial>();
  const baseline = trials.find((item) => isBaselineTrial(item)) ?? null;

  for (const trial of trials) {
    if (picked.size >= 2) break;
    if (isWinnerTrial(trial, bestIds, noImprovement)) {
      picked.set(trial.trial_id, trial);
    }
  }

  const limit = baseline ? MAX_COLLAPSED_ROWS - 1 : MAX_COLLAPSED_ROWS;
  for (let i = trials.length - 1; i >= 0 && picked.size < limit; i -= 1) {
    const trial = trials[i];
    if (baseline && trial.trial_id === baseline.trial_id) continue;
    picked.set(trial.trial_id, trial);
  }
  if (baseline) picked.set(baseline.trial_id, baseline);

  return Array.from(picked.values()).sort((a, b) =>
    compareKeyTrials(a, b, bestIds, noImprovement)
  );
};

export const findActiveTrial = (study: StudyRecord): StudyTrial | null => {
  for (let i = study.trials.length - 1; i >= 0; i -= 1) {
    if (isTrialRunning(study.trials[i])) return study.trials[i];
  }
  for (let i = study.trials.length - 1; i >= 0; i -= 1) {
    const trial = study.trials[i];
    if (!isBaselineTrial(trial) && (trial.change_summary || trial.hypothesis)) {
      return trial;
    }
  }
  return null;
};

export const findWinningTrial = (
  study: StudyRecord,
  bestIds: ReadonlySet<string>
): StudyTrial | null => {
  if (isStudyNoImprovement(study)) return null;
  return study.trials.find((trial) => isWinnerTrial(trial, bestIds)) ?? null;
};

const formatPValue = (value: number): string =>
  value < 0.0001 ? "< 0.0001" : value.toFixed(4);

export const formatPairedTooltip = (
  study: StudyRecord,
  tStudy: StudyTranslator
): string | undefined => {
  const conclusion = study.conclusion;
  if (!conclusion) return undefined;
  const parts: string[] = [];
  const candidateCount = conclusion.holdout_candidates_count ?? 0;
  if (candidateCount >= 2) {
    parts.push(
      tStudy("card.validation.multiCandidatesTooltip", {
        count: candidateCount,
      })
    );
  }
  const adjustedP = conclusion.paired_p_adj ?? null;
  if (candidateCount >= 2 && adjustedP !== null) {
    parts.push(
      tStudy("card.validation.pairedAdjustedTooltip", {
        p: formatPValue(adjustedP),
      })
    );
  } else {
    const rawP = conclusion.paired_mcnemar_p ?? adjustedP;
    if (rawP !== null) {
      parts.push(
        tStudy("card.validation.pairedTooltip", { p: formatPValue(rawP) })
      );
    }
  }
  if (conclusion.paired_summary) parts.push(conclusion.paired_summary);
  return parts.length > 0 ? parts.join(" · ") : undefined;
};

const PRIOR_DIRECTION_KEYS: Record<string, StudyMessageKey> = {
  widen: "exp.priorDir.widen",
  tighten: "exp.priorDir.tighten",
  enable: "exp.priorDir.enable",
  disable: "exp.priorDir.disable",
  explore: "exp.priorDir.explore",
  increase: "exp.priorDir.increase",
  decrease: "exp.priorDir.decrease",
  higher: "exp.priorDir.increase",
  lower: "exp.priorDir.decrease",
  interior: "exp.priorDir.interior",
  categorical: "exp.priorDir.categorical",
};

const formatPriorRange = (
  range: [number, number] | null | undefined
): string => {
  if (!range) return "";
  const [lo, hi] = range;
  if (Math.abs(lo - hi) < 1e-9) return `(${formatCompactNumber(lo)})`;
  return `(${formatCompactNumber(lo)}–${formatCompactNumber(hi)})`;
};

export const formatParamPriorSummaries = (
  priors: Record<string, ParamPriorSpec> | undefined,
  tStudy: StudyTranslator
): string[] => {
  if (!priors) return [];
  const items: string[] = [];
  for (const [paramName, spec] of Object.entries(priors)) {
    const dirKey = spec.direction
      ? PRIOR_DIRECTION_KEYS[spec.direction.trim().toLowerCase()]
      : undefined;
    const rangeText = formatPriorRange(spec.observed_range);
    if (dirKey) {
      const label = `${tStudy(dirKey)} ${paramName}`;
      items.push(rangeText ? `${label} ${rangeText}` : label);
    } else if (rangeText) {
      items.push(`${paramName} ${rangeText}`);
    }
  }
  return items;
};
