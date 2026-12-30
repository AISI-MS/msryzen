---
name: parameter-search
description: Belief-card parameter optimization workflow using study_init, study_suggest, study_record, and study_conclude with calibrated Gaussian-process Soft BMA, deterministic observable checks, and holdout verification.
---

# Parameter Search Workflow (Belief-Card Loop)

Use this workflow whenever optimizing tool parameters, comparing configurations, or searching for robust settings for any registered tool.

## Step 1 — Initialize (`study_init`)
1. Specify `goal`, `tools`, `outcome_kind` (`scalar`, `multi`, `boolean`, or `discovery`), and deterministic `objective_spec`.
2. Freeze non-negotiable constraints in `invariants` (`locked_params`, `input_fingerprints`, `max_duration_s`) and lock parameter bounds in `frozen_search_space` when fixed.
3. Optionally pass `min_search_trials` (`0..budget_trials`) to enforce a minimum number of valid search trials before `study_conclude` on scalar/multi studies.
4. Declare up to 3 `diagnostic_spec` items (`file_glob`, `value_column`, `stats`) so `study_record` computes deterministic diagnostics for card observables.
5. Separate `train_inputs` and `holdout_inputs` when validation data exists; never tune on `holdout_inputs`.
6. Review `recalled_experiences`; recalled rules enter as wide-uncertainty `experience` priors and are re-tested on the current task.

## Step 2 — Baseline Trial 0 & Diagnostic Evidence
1. Run the default configuration on `train_inputs` via `run_tool` and record it with `study_record(role="baseline")`.
2. Before authoring hypotheses, inspect Trial 0 outputs and domain references:
   - Parse tool outputs using `/skills/ms-parsers/scripts/` (preferred over ad-hoc parsers) or short Python scripts on `/runs/<run_id>/`.
   - Read the target tool's `PARAMETERS.md` (beside its plugin `SKILL.md`, when present) for stage mechanics, parameter interactions, and diagnostic signs.
   - When chemical shifts, sequence annotations, or external references matter, query `/skills/ptm-dictionary/` (offline Unimod lookup; use `--expand-per-residue` when per-site complexity or zero-hit attribution matters), `/skills/uniprot/`, or configured MCP tools.
   - When optimizing an open symbolic set (e.g., variable modifications), prune zero-hit items before locking into numerical tuning, exclude `±1/±2 Da` isotope-error zones from clean modification counts, anchor numerical tuning on the parsimonious symbolic winner, and apply a symmetric Occam threshold during final refinement.

## Step 3 — Author Belief Cards & Iterate (`t = 1..budget_trials`)
Repeat while `search_trials_remaining > 0` (`budget_trials` counts only `role="search"` trials; exceeding budget fails closed):
1. Call `study_suggest` with optional `belief_cards`, `retire_card_ids`, and `proposed_candidates`:
   - Keep at most **8 active cards**; each card targets **1–3 parameters** via `region: {"<param>": [lo, hi]}` (continuous/int) or `{"<param>": [val, ...]}` (discrete/bool).
   - Key `effects` strictly by an `objective_spec` key declared in `study_init` (NEVER a parameter name): `effects: {"<objective_key>": {"direction": "up"|"down", "magnitude": "small"|"medium"|"large", "confidence": "low"|"medium"|"high"}}`. Never hand-tune numerical weights; the backend calibrates priors with uncertainty floors.
   - Set `source` honestly:
     - `measured`: directly corroborated by current-study output diagnostics (max confidence `high`).
     - `documentation`: derived from `PARAMETERS.md` or external Unimod / UniProt / MCP lookups without current-study measurement (capped at `medium`).
     - `experience`: recalled cross-study memory (capped at `low`).
     - `general_knowledge`: domain reasoning without direct evidence (capped at `low`).
   - Provide concise `cause` and `evidence`, plus an optional falsifiable `observable` (`key`, `op`: `increase`/`decrease`/`in_band`, `target` or `min_rel_delta`) referencing a declared diagnostic key. Avoid thresholds already satisfied at baseline (graded `vacuous`).
   - The first `study_suggest` in a round atomically freezes `selected_params` (`frozen_at`); repeating `study_suggest` in the same round returns the exact same frozen suggestion.
2. Execute the returned authoritative `selected_params` on `train_inputs` via `run_tool`.
3. Call `study_record(role="search", run_id=...)` and inspect:
   - `card_checks`: deterministic `confirmed`, `refuted`, `vacuous`, or `not_tested` verdicts on cards frozen before run start.
   - `changed_axes_vs_x0` & `changed_axes_vs_prev_incumbent`: verify whether a trial tested a card cleanly or moved multiple axes before attributing gains or drops to a single hypothesis.
   - `card_posteriors` & `gate_weight` (from `study_suggest`): how strongly the data supports active cards vs the card-free model.
   - `followed_suggestion`, `declared_incumbent_trial_id`, `landscape_feedback`, and `stop_recommended` (advisory only; do not prematurely stop inside fixed-budget studies).
4. Revise or retire refuted/redundant cards only when new evidence warrants it—no need to rewrite cards every round.

## Step 4 — Holdout Verification & Conclusion (`study_conclude`)
1. When `holdout_inputs` are configured, run the baseline config on `holdout_inputs` and record `role="holdout_baseline"`.
2. Execute the top training finalist(s) from `recommended_finalists` (selected via Post-LCB and anchored by `declared_incumbent_trial_id`) on `holdout_inputs` via `run_tool` and record `role="holdout_best"` with `source_trial_id="<trial_id>"`.
3. Call `study_conclude(study_id=...)`. The backend enforces `min_search_trials`, runs paired statistical verification when applicable, updates rule utilities, and promotes causal rules into long-term memory only when verified and not refuted by card observables.
