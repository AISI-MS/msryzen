---
name: dia-proteomics
description: >-
  End-to-end DIA proteomics SOP covering intake QC, staggered-window demultiplexing,
  sample-manifest grouping, DIA-NN standalone or FragPipe DIA_SpecLib_Quant, and matrix/FDR QC.
---

# DIA Proteomics SOP

Use this workflow for Data-Independent Acquisition (DIA) proteomics studies, supporting both library-free deep-learning prediction and spectral-library quantification. Always read each tool's plugin `SKILL.md` before calling `run_tool`.

## 1. Intake QC & Window Readiness

- Run `/skills/ms-intake-qc/SKILL.md` to verify input files (`.raw`, `.d`, `.wiff`, `.mzML`), gradient lengths, and MS1/MS2 scan counts across all runs.
- If the acquisition uses staggered/overlapping DIA windows, demultiplex spectra first with `msconvert` (see `msconvert` `SKILL.md`) before searching.
- For multi-condition studies, build an explicit experimental grouping sheet with `run_tool(tool="sample-manifest", ...)` so condition and replicate mappings are locked in prior to downstream matrix QC.
- Confirm whether the user has an existing spectral library (`.speclib`/`.tsv`) or wants library-free FASTA prediction.

## 2. DIA Engine Selection

Choose between standalone DIA-NN and the integrated FragPipe DIA workflow:

- **Route A — Standalone DIA-NN (`diann`)**:
  Ideal for direct library-free DIA search from a FASTA database or targeted extraction against an existing spectral library, with match-between-runs (MBR) for multi-run cohorts. Read `diann`'s `SKILL.md` for required inputs and thread/memory behavior.
- **Route B — Integrated FragPipe DIA (`fragpipe`)**:
  Ideal when building an empirical/hybrid spectral library or using FragPipe's `DIA_SpecLib_Quant` workflow end-to-end (including optional DDA+DIA hybrid libraries). Read `fragpipe`'s `SKILL.md` before selecting `DIA_SpecLib_Quant`.

Use `background=True` on multi-run DIA jobs and track execution via `check_run`.

## 3. Matrix & FDR Quality Control

Inspect the produced quantification reports (`report.tsv`, `report.pg_matrix.tsv`, `report.pr_matrix.tsv`, or FragPipe's combined DIA matrices) via concise Python scripts in `execute`:

- **FDR & identification depth**: count precursors (`Precursor.Id`) and protein groups (`Protein.Group`) passing 1% precursor/protein Q-value (`Q.Value <= 0.01`, `PG.Q.Value <= 0.01` / `Global.PG.Q.Value <= 0.01`) per run and globally.
- **Data completeness**: compute per-run quantified protein/precursor counts and overall matrix missing-value percentage; flag drop-out runs early.
- **Chromatographic & quantitative stability**: check retention-time alignment consistency, mass accuracy, intensity normalization balance across runs, and within-group replicate median CV.

## 4. Reporting

Report the workflow route (library-free vs spectral library, MBR status), exact FDR cutoffs, per-run and global precursor/protein-group counts, data completeness, replicate CV summary, and paths to the quantitative matrices in `/runs/<run_id>/`.
