export type StudyPhase =
  | "baseline"
  | "exploring"
  | "verifying"
  | "done"
  | "cancelled";

export type StudyOutcomeKind = "scalar" | "multi" | "boolean" | "discovery";

export type StudyTrialBadge = "baseline" | "best" | "pareto" | "pass" | "fail";

export type StudyValidationMode =
  | "holdout_verified"
  | "single_sample"
  | "no_improvement";

export type StudyObjectiveKind = "scalar" | "boolean" | "discovery";

export type StudyObjectiveDirection = "max" | "min";

export type StudyObjectiveSpec = {
  key: string;
  label: string;
  kind: StudyObjectiveKind;
  unit?: string | null;
  direction?: StudyObjectiveDirection | null;
};

export type StudyInvariants = {
  locked_params: Record<string, unknown>;
  input_fingerprints: Record<string, string>;
  max_duration_s: number | null;
};

export type StudySplit = {
  train: string[];
  holdout: string[];
};

export type StudyOutcomeItem = {
  key: string;
  label: string;
  kind: StudyObjectiveKind;
  value?: number | null;
  unit?: string | null;
  direction?: StudyObjectiveDirection | null;
  baseline?: number | null;
  passed?: boolean | null;
  summary?: string | null;
};

export type StudyTrial = {
  trial_id: string;
  trial_index: number;
  role: string;
  status: string;
  badge: StudyTrialBadge | null;
  run_ids: string[];
  parent_trial_id: string | null;
  source_trial_id?: string | null;
  change_summary: string;
  hypothesis: string;
  cited_ids: string[];
  constraints_ok: boolean;
  constraint_violations: string[];
  outcomes: StudyOutcomeItem[];
  evidence_note: string | null;
  param_sig: string;
  created_at: string | null;
};

export type StudyRsiSummary = {
  recalled_count: number;
  q_updated: string[];
  added: string[];
  edited: string[];
  retired: string[];
};

export type StudyConclusion = {
  validation_mode: StudyValidationMode;
  best_trial_ids: string[];
  winning_run_ids: string[];
  failed_run_ids: string[];
  paired_mcnemar_p: number | null;
  paired_p_adj?: number | null;
  holdout_candidates_count?: number;
  paired_summary: string | null;
  reward_r: number | null;
  rsi_summary: StudyRsiSummary;
};

export type StudyRecord = {
  study_id: string;
  thread_id: string | null;
  phase: StudyPhase;
  goal: string;
  tools: string[];
  outcome_kind: StudyOutcomeKind;
  objective_spec: StudyObjectiveSpec[];
  invariants: StudyInvariants;
  split: StudySplit;
  budget_trials: number;
  recalled_exp_ids: string[];
  trials: StudyTrial[];
  archive_branch_heads: string[];
  conclusion: StudyConclusion | null;
  created_at: string | null;
  updated_at: string | null;
};

export type SearchExperienceKind = "prior" | "pitfall" | "strategy";

export type ParamPriorSpec = {
  direction?: string;
  observed_range?: [number, number] | null;
};

export type SearchExperienceEntry = {
  id: string;
  artifact_type: string;
  kind: SearchExperienceKind;
  scope_tools: string[];
  tool_versions: Record<string, string>;
  when: Record<string, unknown>;
  content: string;
  q_value: number;
  confidence_v: number;
  uses: number;
  evidence_studies: string[];
  param_priors?: Record<string, ParamPriorSpec>;
  updated_at: string | null;
};

export type RetiredExperienceEntry = {
  id: string;
  signature: string;
  retired_at: string | null;
  reason: string;
  scope_tools: string[];
  content: string;
  kind: SearchExperienceKind | null;
  uses: number;
};

export type SearchLibraryOverview = {
  active: SearchExperienceEntry[];
  graveyard: RetiredExperienceEntry[];
};
