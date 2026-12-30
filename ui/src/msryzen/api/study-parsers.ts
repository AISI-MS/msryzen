import type {
  ParamPriorSpec,
  RetiredExperienceEntry,
  SearchExperienceEntry,
  SearchExperienceKind,
  SearchLibraryOverview,
  StudyConclusion,
  StudyInvariants,
  StudyObjectiveDirection,
  StudyObjectiveKind,
  StudyObjectiveSpec,
  StudyOutcomeItem,
  StudyOutcomeKind,
  StudyPhase,
  StudyRecord,
  StudyRsiSummary,
  StudySplit,
  StudyTrial,
  StudyTrialBadge,
  StudyValidationMode,
} from "@/msryzen/types";
import { isRecord, readString } from "@/msryzen/api/parsers";

const STUDY_PHASES = new Set<string>([
  "baseline",
  "exploring",
  "verifying",
  "done",
  "cancelled",
]);

const OUTCOME_KINDS = new Set<string>([
  "scalar",
  "multi",
  "boolean",
  "discovery",
]);

const OBJECTIVE_KINDS = new Set<string>(["scalar", "boolean", "discovery"]);

const TRIAL_BADGES = new Set<string>([
  "baseline",
  "best",
  "pareto",
  "pass",
  "fail",
]);

const VALIDATION_MODES = new Set<string>([
  "holdout_verified",
  "single_sample",
  "no_improvement",
]);

const EXPERIENCE_KINDS = new Set<string>(["prior", "pitfall", "strategy"]);

const readNullableString = (value: unknown): string | null =>
  typeof value === "string" && value.length > 0 ? value : null;

const readNullableNumber = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;

const readNullableBoolean = (value: unknown): boolean | null =>
  typeof value === "boolean" ? value : null;

const readNumber = (value: unknown, fallback = 0): number =>
  typeof value === "number" && Number.isFinite(value) ? value : fallback;

const readStringArray = (value: unknown): string[] => {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
};

const readStringMap = (value: unknown): Record<string, string> => {
  if (!isRecord(value)) return {};
  const result: Record<string, string> = {};
  for (const [k, v] of Object.entries(value)) {
    if (typeof v === "string") result[k] = v;
  }
  return result;
};

const parsePhase = (value: unknown): StudyPhase =>
  typeof value === "string" && STUDY_PHASES.has(value)
    ? (value as StudyPhase)
    : "exploring";

const parseOutcomeKind = (value: unknown): StudyOutcomeKind =>
  typeof value === "string" && OUTCOME_KINDS.has(value)
    ? (value as StudyOutcomeKind)
    : "scalar";

const parseObjectiveKind = (value: unknown): StudyObjectiveKind =>
  typeof value === "string" && OBJECTIVE_KINDS.has(value)
    ? (value as StudyObjectiveKind)
    : "scalar";

const parseDirection = (value: unknown): StudyObjectiveDirection | null => {
  if (value === "max" || value === "min") return value;
  return null;
};

const parseBadge = (value: unknown): StudyTrialBadge | null =>
  typeof value === "string" && TRIAL_BADGES.has(value)
    ? (value as StudyTrialBadge)
    : null;

const parseValidationMode = (value: unknown): StudyValidationMode =>
  typeof value === "string" && VALIDATION_MODES.has(value)
    ? (value as StudyValidationMode)
    : "single_sample";

const parseExperienceKind = (value: unknown): SearchExperienceKind =>
  typeof value === "string" && EXPERIENCE_KINDS.has(value)
    ? (value as SearchExperienceKind)
    : "strategy";

const parseObjectiveSpecList = (raw: unknown): StudyObjectiveSpec[] => {
  if (!Array.isArray(raw)) return [];
  const items: StudyObjectiveSpec[] = [];
  for (const entry of raw) {
    if (!isRecord(entry)) continue;
    const key = readString(entry.key);
    const label = readString(entry.label, key);
    if (!key && !label) continue;
    items.push({
      key: key || label,
      label: label || key,
      kind: parseObjectiveKind(entry.kind),
      unit: readNullableString(entry.unit),
      direction: parseDirection(entry.direction),
    });
  }
  return items;
};

const parseInvariants = (payload: unknown): StudyInvariants => {
  if (!isRecord(payload)) {
    return {
      locked_params: {},
      input_fingerprints: {},
      max_duration_s: null,
    };
  }
  return {
    locked_params: isRecord(payload.locked_params)
      ? { ...payload.locked_params }
      : {},
    input_fingerprints: readStringMap(payload.input_fingerprints),
    max_duration_s: readNullableNumber(payload.max_duration_s),
  };
};

const parseSplit = (raw: unknown): StudySplit => {
  if (!isRecord(raw)) return { train: [], holdout: [] };
  return {
    train: readStringArray(raw.train),
    holdout: readStringArray(raw.holdout),
  };
};

const parseOutcomeItems = (raw: unknown): StudyOutcomeItem[] => {
  if (!Array.isArray(raw)) return [];
  const items: StudyOutcomeItem[] = [];
  for (const entry of raw) {
    if (!isRecord(entry)) continue;
    const key = readString(entry.key);
    const label = readString(entry.label, key);
    if (!key && !label) continue;
    items.push({
      key: key || label,
      label: label || key,
      kind: parseObjectiveKind(entry.kind),
      value: readNullableNumber(entry.value),
      unit: readNullableString(entry.unit),
      direction: parseDirection(entry.direction),
      baseline: readNullableNumber(entry.baseline),
      passed: readNullableBoolean(entry.passed),
      summary: readNullableString(entry.summary),
    });
  }
  return items;
};

const readTrialIndex = (value: unknown, fallback: number): number => {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) {
    return value;
  }
  return fallback;
};

const parseTrial = (raw: unknown, fallbackIndex: number): StudyTrial | null => {
  if (!isRecord(raw)) return null;
  const trialId = readString(raw.trial_id, `t${fallbackIndex}`);
  return {
    trial_id: trialId,
    trial_index: readTrialIndex(raw.trial_index, fallbackIndex),
    role: readString(raw.role, "search"),
    status: readString(raw.status, "done"),
    badge: parseBadge(raw.badge),
    run_ids: readStringArray(raw.run_ids),
    parent_trial_id: readNullableString(raw.parent_trial_id),
    source_trial_id: readNullableString(raw.source_trial_id),
    change_summary: readString(raw.change_summary),
    hypothesis: readString(raw.hypothesis),
    cited_ids: readStringArray(raw.cited_ids),
    constraints_ok:
      typeof raw.constraints_ok === "boolean" ? raw.constraints_ok : true,
    constraint_violations: readStringArray(raw.constraint_violations),
    outcomes: parseOutcomeItems(raw.outcomes),
    evidence_note: readNullableString(raw.evidence_note),
    param_sig: readString(raw.param_sig),
    created_at:
      readNullableString(raw.recorded_at) ?? readNullableString(raw.created_at),
  };
};

const formatPairedMcNemarSummary = (raw: unknown): string | null => {
  if (!isRecord(raw)) return null;
  const gained = readNullableNumber(raw.gained);
  const lost = readNullableNumber(raw.lost);
  if (gained === null || lost === null) return null;
  const parts: string[] = [`+${gained} / -${lost}`];
  const nRef = readNullableNumber(raw.n_ref);
  const nCand = readNullableNumber(raw.n_cand);
  if (nRef !== null && nCand !== null) {
    parts.push(`${nRef} → ${nCand}`);
  }
  return parts.join(" · ");
};

const parseRsiSummary = (raw: unknown): StudyRsiSummary => {
  if (!isRecord(raw)) {
    return { recalled_count: 0, q_updated: [], added: [], edited: [], retired: [] };
  }
  return {
    recalled_count: readNumber(raw.recalled_count, 0),
    q_updated: readStringArray(raw.q_updated),
    added: readStringArray(raw.added),
    edited: readStringArray(raw.edited),
    retired: readStringArray(raw.retired),
  };
};

const parseConclusion = (raw: unknown): StudyConclusion | null => {
  if (!isRecord(raw)) return null;
  const pairedObj = isRecord(raw.paired_mcnemar) ? raw.paired_mcnemar : null;
  const pairedP =
    readNullableNumber(raw.paired_mcnemar_p) ??
    (pairedObj ? readNullableNumber(pairedObj.p_gain) : null);
  const pairedPAdj =
    readNullableNumber(raw.paired_mcnemar_p_adj) ??
    readNullableNumber(raw.paired_p_adj) ??
    (pairedObj ? readNullableNumber(pairedObj.p_adj) : null);
  const holdoutCandidatesCount = Array.isArray(raw.holdout_candidates)
    ? raw.holdout_candidates.length
    : Math.max(0, Math.floor(readNumber(raw.holdout_candidates_count, 0)));
  const pairedSummary =
    readNullableString(raw.paired_summary) ??
    formatPairedMcNemarSummary(pairedObj);
  return {
    validation_mode: parseValidationMode(raw.validation_mode),
    best_trial_ids: readStringArray(raw.best_trial_ids),
    winning_run_ids: readStringArray(raw.winning_run_ids),
    failed_run_ids: readStringArray(raw.failed_run_ids),
    paired_mcnemar_p: pairedP,
    paired_p_adj: pairedPAdj,
    holdout_candidates_count: holdoutCandidatesCount,
    paired_summary: pairedSummary,
    reward_r: readNullableNumber(raw.reward_r),
    rsi_summary: parseRsiSummary(raw.rsi_summary),
  };
};

export const parseStudyRecord = (raw: unknown): StudyRecord => {
  if (!isRecord(raw)) {
    throw new Error("Invalid study payload");
  }
  const studyId = readString(raw.study_id);
  if (!studyId) {
    throw new Error("Missing study_id");
  }
  const rawTrials = Array.isArray(raw.trials) ? raw.trials : [];
  const trials: StudyTrial[] = [];
  for (let idx = 0; idx < rawTrials.length; idx += 1) {
    const parsed = parseTrial(rawTrials[idx], idx);
    if (parsed) trials.push(parsed);
  }
  return {
    study_id: studyId,
    thread_id: readNullableString(raw.thread_id),
    phase: parsePhase(raw.phase),
    goal: readString(raw.goal),
    tools: readStringArray(raw.tools),
    outcome_kind: parseOutcomeKind(raw.outcome_kind),
    objective_spec: parseObjectiveSpecList(raw.objective_spec),
    invariants: parseInvariants(raw.invariants),
    split: parseSplit(raw.split),
    budget_trials: Math.max(0, readNumber(raw.budget_trials, 0)),
    recalled_exp_ids: readStringArray(raw.recalled_exp_ids),
    trials,
    archive_branch_heads: readStringArray(raw.archive_branch_heads),
    conclusion: parseConclusion(raw.conclusion),
    created_at: readNullableString(raw.created_at),
    updated_at: readNullableString(raw.updated_at),
  };
};

export const parseStudyList = (raw: unknown): StudyRecord[] => {
  const list = isRecord(raw) ? raw.studies : raw;
  if (!Array.isArray(list)) return [];
  const studies: StudyRecord[] = [];
  for (const item of list) {
    try {
      studies.push(parseStudyRecord(item));
    } catch {
      // Skip malformed study entries rather than breaking the whole list.
    }
  }
  return studies;
};

const parseObservedRange = (value: unknown): [number, number] | null => {
  if (!Array.isArray(value) || value.length !== 2) return null;
  const lo = readNullableNumber(value[0]);
  const hi = readNullableNumber(value[1]);
  if (lo === null || hi === null) return null;
  return [lo, hi];
};

const parseParamPriorSpec = (value: unknown): ParamPriorSpec | null => {
  if (!isRecord(value)) return null;
  const direction = readNullableString(value.direction);
  const observedRange = parseObservedRange(value.observed_range);
  if (!direction && !observedRange) return null;
  const spec: ParamPriorSpec = { observed_range: observedRange };
  if (direction) spec.direction = direction;
  return spec;
};

const parseParamPriors = (raw: unknown): Record<string, ParamPriorSpec> => {
  if (!isRecord(raw)) return {};
  const result: Record<string, ParamPriorSpec> = {};
  for (const [paramName, spec] of Object.entries(raw)) {
    const trimmed = paramName.trim();
    if (!trimmed) continue;
    const parsed = parseParamPriorSpec(spec);
    if (parsed) result[trimmed] = parsed;
  }
  return result;
};

export const parseSearchExperienceEntry = (
  payload: unknown
): SearchExperienceEntry => {
  if (!isRecord(payload)) {
    throw new Error("Invalid search experience entry");
  }
  const id = readString(payload.id);
  if (!id) {
    throw new Error("Missing search experience id");
  }
  return {
    id,
    artifact_type: readString(payload.artifact_type, "rule"),
    kind: parseExperienceKind(payload.kind),
    scope_tools: readStringArray(payload.scope_tools),
    tool_versions: readStringMap(payload.tool_versions),
    when: isRecord(payload.when) ? { ...payload.when } : {},
    content: readString(payload.content),
    q_value: readNumber(payload.q_value, 0.5),
    confidence_v: readNumber(payload.confidence_v, 0),
    uses: Math.max(0, readNumber(payload.uses, 0)),
    evidence_studies: readStringArray(payload.evidence_studies),
    param_priors: parseParamPriors(payload.param_priors),
    updated_at: readNullableString(payload.updated_at),
  };
};

const parseRetiredEntry = (raw: unknown): RetiredExperienceEntry | null => {
  if (!isRecord(raw)) return null;
  const id = readString(raw.id);
  if (!id) return null;
  const rawKind = raw.kind;
  const kind =
    typeof rawKind === "string" && EXPERIENCE_KINDS.has(rawKind)
      ? (rawKind as SearchExperienceKind)
      : null;
  return {
    id,
    signature: readString(raw.signature),
    retired_at: readNullableString(raw.retired_at),
    reason: readString(raw.reason),
    scope_tools: readStringArray(raw.scope_tools),
    content: readString(raw.content),
    kind,
    uses: Math.max(0, readNumber(raw.uses, 0)),
  };
};

export const parseSearchLibraryOverview = (
  raw: unknown
): SearchLibraryOverview => {
  if (!isRecord(raw)) return { active: [], graveyard: [] };
  const active: SearchExperienceEntry[] = [];
  if (Array.isArray(raw.active)) {
    for (const item of raw.active) {
      try {
        active.push(parseSearchExperienceEntry(item));
      } catch {
        // Ignore malformed entries to keep the management view usable.
      }
    }
  }
  const graveyard: RetiredExperienceEntry[] = [];
  if (Array.isArray(raw.graveyard)) {
    for (const item of raw.graveyard) {
      const parsed = parseRetiredEntry(item);
      if (parsed) graveyard.push(parsed);
    }
  }
  return { active, graveyard };
};
