---
name: bottomup-dda
description: >-
  End-to-end bottom-up DDA proteomics SOP covering intake QC, sample-manifest
  grouping, FragPipe (Default/LFQ-MBR/TMT/Open) or Sage fast search, and quantitative matrix QC.
---

# Bottom-Up DDA Proteomics SOP

Use this workflow for enzymatically digested DDA proteomics datasets (label-free quantification, isobaric TMT labeling, or fast exploratory searches). Always read each tool's plugin `SKILL.md` before calling `run_tool`.

## 1. Intake QC & Experimental Design

- Run `/skills/ms-intake-qc/SKILL.md` to confirm spectra format (`.raw`, `.d`, or centroided `.mzML`), FASTA database presence, MS1/MS2 scan counts, and gradient consistency across runs.
- For multi-sample or multi-condition cohorts, generate a structured grouping manifest first with `run_tool(tool="sample-manifest", ...)` so condition, bioreplicate, and fraction assignments are explicit and auditable before quantification.
- Verify labeling scheme (LFQ vs TMT10/TMT16), enzyme/digestion assumptions, and fixed/variable modifications with the user if not stated.
- Confirm whether the FASTA already includes decoys/contaminants or whether the selected workflow generates them automatically.

## 2. Search Engine & Workflow Selection

Choose the engine matching the study goal and available installation:

- **Route A — FragPipe Full Quantitative Workflows (`fragpipe`)**:
  Best for production LFQ, MBR, TMT, or open-modification discovery. Read `fragpipe`'s `SKILL.md` to select the appropriate built-in workflow template (e.g., `Default`, `LFQ-MBR`, `TMT10`, `TMT16`, or `Open`) or supply a user-provided `.workflow` file.
  - Submit `fragpipe` with `background=True` for multi-file cohorts and monitor progress with `check_run` (never sleep-poll in shell).
- **Route B — Fast Lightweight DDA Search (`sage`)**:
  Best for rapid QC, parameter scouting, or label-free DDA identification directly on centroided `.mzML` files when a lightweight single-binary run is preferred. Read `sage`'s `SKILL.md` before configuring search and LFQ options.

## 3. Result Inspection & Quality Control

After completion, inspect the run directory outputs using `execute` with concise Python checks on the produced TSV matrices:

- **Identification depth & FDR**: summarize total PSMs (`psm.tsv` or `results.sage.tsv`), unique peptide sequences (`combined_peptide.tsv`), and quantified protein groups (`combined_protein.tsv`) at 1% FDR. Confirm decoys/contaminants are properly filtered or annotated.
- **Mass & digestion sanity**: check precursor mass error distribution, missed-cleavage fraction, and modification rates to catch wrong fixed modifications or miscalibrated runs.
- **Quantification & replicate consistency**: evaluate per-sample missing-value rates, intensity distributions (median/IQR across runs), and replicate correlation or CV within each experimental group from the manifest.
- **Isobaric / TMT checks**: when running TMT workflows, confirm channel-to-sample mapping, bridge/reference normalization across plexes, and absence of empty reporter channels.

## 4. Reporting

Present a concise summary table per sample/condition (PSMs, peptides, proteins, missingness), note the exact workflow/engine and FDR criteria used, flag any outlier runs or high missingness, and reference the exact `/runs/<run_id>/...` result paths.
